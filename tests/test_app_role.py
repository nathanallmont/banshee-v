"""Item 27: programs on the host use the radio, each as its own node (app interface AC1 to AC11)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet import Packet

from banshee_v import app_server, carriers, compact
from banshee_v.app_role import MAX_BACKLOG, MAX_HELD, AppHost, AppRole
from banshee_v.budget import AirtimeBudget
from banshee_v.channel_keys import ChannelKeys
from banshee_v.classes import BULK, CHAT
from banshee_v.data_link import DataLink, NodeKeys
from banshee_v.envelope import COMPACT, TEST
from banshee_v.keys import write_key_file
from banshee_v.known_paths import KnownPaths
from banshee_v.listen import ListenRules
from banshee_v.roles import RoleManager
from banshee_v.route_map import RouteMap
from banshee_v.service import on_heard
from banshee_v.switch import RadioSwitch, TxResult
from fake_radio import FakeRadio
from test_roles import LORA, EchoRole

RADIO = {
    "frequency": 869_618_000,
    "bandwidth": 62_500,
    "spreading_factor": 8,
    "coding_rate": 8,
    "tx_power": 10,
}
TOKENS = {"bot": "b" * 43, "two": "t" * 43}
SEEDS = {"bot": b"\x02" * 32, "two": b"\x03" * 32}
FRIEND = LocalIdentity(b"\x01" * 32)
FRIEND_KEY = bytes(FRIEND.get_public_key())


def key_of(name: str) -> bytes:
    return bytes(LocalIdentity(SEEDS[name]).get_public_key())


class Host:
    """Two apps and an ordinary role on one fake radio."""

    def __init__(
        self, tmp_path: Path, radio: FakeRadio, share: float, total: float, known: bool
    ) -> None:
        files = []
        for name, seed in SEEDS.items():
            files.append(tmp_path / f"{name}.key")
            write_key_file(files[-1], seed)
        self.data = DataLink(
            ChannelKeys(tmp_path / "c.json"), NodeKeys(lambda: files), peers=[FRIEND_KEY]
        )
        self.host = AppHost()
        self.host.data = self.data
        self.routes = RouteMap()
        if known:  # Item 31.
            self.host.paths = KnownPaths(self.routes)
        self.host.figures = lambda: {
            "airtime_used_s": 1.5,
            "airtime_limit_s": 360.0,
            "airtime_window_s": 3600.0,
            "airtime_by_class": {"chat": 1.5},
            "roles": [{"name": "bot", "state": "running", "location": [1, 2], "allow": ["x"]}],
        }
        self.apps = {
            name: AppRole(
                seed=seed,
                node_name=f"{name} node",
                port=0,
                state_file=tmp_path / f"{name}.json",
                radio_config=RADIO,
                token=TOKENS[name],
                advert_interval_hours=0,
                data_channels=("Family",) if name == "bot" else (),
                host=self.host,
            )
            for name, seed in SEEDS.items()
        }
        self.radio = radio
        budget = AirtimeBudget(
            total_fraction=total,
            window_s=3600,
            shares={"bot": share, "two": share, "other": 0.01},
        )
        self.switch = RadioSwitch(
            radio,
            budget,
            LORA,
            on_heard=on_heard(None, self.routes, None, self.data),
            on_sent_by=self.data.sent,
        )
        self.other = EchoRole()
        self.manager = RoleManager(
            self.switch, {**self.apps, "other": self.other}, stale_after_s=600
        )
        self.data.attach(self.manager.send_as)
        self.http: aiohttp.ClientSession = None  # type: ignore[assignment]

    def url(self, path: str, app: str = "bot") -> str:
        listening = self.apps[app].listening
        assert listening is not None
        return f"http://{listening[0]}:{listening[1]}{path}"

    async def call(
        self, method: str, path: str, body: Any = None, *, app: str = "bot", token: str = ""
    ) -> tuple[int, dict[str, Any]]:
        headers = {"Authorization": f"Bearer {token or TOKENS[app]}"}
        async with self.http.request(
            method, self.url(path, app), json=body, headers=headers
        ) as answer:
            return answer.status, await answer.json()

    async def events(self, *topics: str, app: str = "bot") -> aiohttp.ClientWebSocketResponse:
        ws = await self.http.ws_connect(
            self.url("/v1/events", app), headers={"Authorization": f"Bearer {TOKENS[app]}"}
        )
        if topics:
            await ws.send_json({"subscribe": list(topics)})
            assert set(topics) <= set((await ws.receive_json(timeout=5))["topics"])
        return ws

    async def meet(self) -> None:
        """The friend's advert, so the apps have it as a contact."""
        from openhop_core.protocol.packet_builder import PacketBuilder

        packet = PacketBuilder.create_advert(
            local_identity=FRIEND, name="Friend", flags=0x81, route_type="direct"
        )
        self.radio.hear(packet.write_to())
        await until(lambda: self.apps["bot"].contacts() and self.apps["two"].contacts())

    def text(self, app: str, text: str) -> None:
        """The friend's direct message to an app's node."""
        from openhop_core.companion.contact_store import ContactProxy
        from openhop_core.companion.models import Contact
        from openhop_core.protocol.packet_builder import PacketBuilder

        contact = ContactProxy(Contact(public_key=key_of(app), name=app, out_path_len=0))
        packet, _ = PacketBuilder.create_text_message(
            contact=contact, local_identity=FRIEND, message=text, message_type="direct"
        )
        self.radio.hear(packet.write_to())

    def sent_kinds(self) -> list[int]:
        kinds = []
        for raw in self.radio.sent:
            packet = Packet()
            packet.read_from(raw)
            kinds.append(int(packet.get_payload_type()))
        return kinds


async def until(true: Callable[[], Any], tries: int = 500) -> None:
    for _ in range(tries):
        if true():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen")


def run(
    tmp_path: Path,
    body: Callable[[Host], Awaitable[None]],
    *,
    radio: FakeRadio | None = None,
    share: float = 0.02,
    total: float = 0.10,
    known: bool = False,
) -> None:
    async def main() -> None:
        h = Host(tmp_path, radio or FakeRadio(), share, total, known)
        await h.switch.start()
        await h.manager.start_all()
        await until(lambda: all(app.listening for app in h.apps.values()))
        h.radio.sent.clear()
        async with aiohttp.ClientSession() as h.http:
            await body(h)
        await h.manager.stop_all()
        await h.switch.stop()

    asyncio.run(main())


def test_ac1_only_the_token_opens_it_and_refusals_are_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(h: Host) -> None:
        assert h.apps["bot"].listening is not None
        assert h.apps["bot"].listening[0] == "127.0.0.1"
        assert (await h.call("GET", "/v1/status"))[0] == 200
        with caplog.at_level(logging.WARNING):
            assert (await h.call("GET", "/v1/status", token="wrong"))[0] == 401
        assert "wrong or missing token" in caplog.text and "bot" in caplog.text
        assert "wrong " not in caplog.text.replace("wrong or missing", "")
        assert (await h.call("GET", "/v1/status", token=TOKENS["two"]))[0] == 401
        async with h.http.get(h.url("/v1/status")) as answer:
            assert answer.status == 401
        async with h.http.get(h.url(f"/v1/status?token={TOKENS['bot']}")) as answer:
            assert answer.status == 401
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await h.http.ws_connect(h.url("/v1/events"))

    run(tmp_path, body)


@pytest.mark.parametrize("address", ["192.168.1.9", "10.0.0.1", "::ffff:192.168.1.9", "", "x"])
def test_ac1_another_machine_is_refused(address: str) -> None:
    assert not app_server.from_this_host(address)


def test_ac1_a_room_server_or_repeater_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        monkeypatch.setattr("banshee_v.isolation.from_guest", lambda *_: True)
        assert (await h.call("GET", "/v1/status"))[0] == 403

    run(tmp_path, body)


def test_ac2_ac4_a_message_to_a_contact_and_a_channel(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        for to in (FRIEND_KEY.hex(), "Friend"):
            status, reply = await h.call("POST", "/v1/messages", {"to": to, "text": "hello"})
            assert (status, reply["result"]) == (200, "sent")
        assert h.sent_kinds() == [2, 2]
        status, reply = await h.call("POST", "/v1/channels", {"name": "#test"})
        assert status == 200
        status, reply = await h.call(
            "POST", "/v1/messages", {"channel": "#test", "text": "hi", "class": "bulk"}
        )
        assert (status, reply["result"]) == (200, "sent")
        assert h.sent_kinds() == [2, 2, 5]
        used = h.switch.budget.used_by_class("bot")
        assert used[CHAT] > 0 and used[BULK] > 0
        assert h.switch.budget.used_s("two") == 0
        assert h.manager.health()["bot"]["packets_out"] == 3

    run(tmp_path, body)


@pytest.mark.parametrize(
    ("body", "status", "says"),
    [
        ({"to": "Friend", "text": "x", "class": "urgent"}, 400, "chat or bulk"),
        ({"to": "Nobody", "text": "x"}, 404, "contact"),
        ({"to": "ab" * 32, "text": "x"}, 404, "contact"),
        ({"channel": "#none", "text": "x"}, 404, "channel"),
        ({"to": "Friend", "channel": "#a", "text": "x"}, 400, "to or channel"),
        ({"text": "x"}, 400, "to or channel"),
        ({"to": "Friend"}, 400, "text"),
        ({"to": "Friend", "text": ""}, 400, "text"),
        ({"to": "Friend", "text": 5}, 400, "text"),
        ({"to": "Friend", "text": "a\0b"}, 400, "text"),
        ({"to": "Friend", "text": "é" * 81}, 400, "160 bytes"),
        ({"to": 5, "text": "x"}, 400, "to"),
        ([1], 400, "object"),
        ("x", 400, "object"),
        (None, 400, "JSON"),
    ],
)
def test_ac3_ac4_a_bad_send_is_refused_and_nothing_goes(
    tmp_path: Path, body: Any, status: int, says: str
) -> None:
    async def check(h: Host) -> None:
        await h.meet()
        got, reply = await h.call("POST", "/v1/messages", body)
        assert got == status and says in reply["error"]
        assert h.radio.sent == []

    run(tmp_path, check)


def test_ac4_over_its_share_is_refused_with_a_wait_and_others_still_send(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        for _ in range(60):
            status, reply = await h.call(
                "POST", "/v1/messages", {"to": "Friend", "text": "x" * 150}
            )
            if status != 200:
                break
        assert status == 429
        assert (reply["result"], reply["reason"]) == ("refused", "over_budget")
        assert reply["wait_s"] > 0
        assert (await h.manager.send_as("other", b"\x01hello")).sent

    run(tmp_path, body, share=0.001, total=0.0125)


def test_ac2_ac5_data_goes_and_comes_only_where_it_may(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        h.data.channels.add("Family")
        h.data.channels.add("Work")
        blob = base64.b64encode(b"\x00\xffhi").decode()
        for where in ({}, {"channel": "Family"}, {"to": FRIEND_KEY.hex()}):
            status, reply = await h.call(
                "POST", "/v1/data", {"kind": "test", "data": blob, **where}
            )
            assert (status, reply["result"], reply["pieces"]) == (200, "sent", 1)
        for bad, status in (
            ({"kind": "test", "data": blob, "channel": "Work"}, 404),
            ({"kind": "none", "data": blob}, 400),
            ({"kind": "test", "data": "%%"}, 400),
            ({"kind": "test", "data": blob, "class": "chat"}, 400),
            ({"kind": "test", "data": blob, "class": "urgent"}, 400),
            ({"kind": "test", "data": blob, "to": "zz"}, 400),
            ({"kind": "test", "data": base64.b64encode(bytes(60_000)).decode()}, 400),
        ):
            assert (await h.call("POST", "/v1/data", bad))[0] == status, bad
        assert len(h.radio.sent) == 3
        read = carriers.read(h.radio.sent[2], channels=[], nodes=[FRIEND], peers=[key_of("bot")])
        assert read is not None and read.source == ("node", key_of("bot"))

        bot, two = await h.events("data:test"), await h.events("data:test", app="two")
        keys = h.data.channels
        packets = [
            carriers.to_channel(TEST, b"p", 1, carriers.PUBLIC_KEY),
            carriers.to_channel(TEST, b"f", 2, keys.key("Family")),
            carriers.to_channel(TEST, b"w", 3, keys.key("Work")),
            carriers.to_node(TEST, b"n", 4, FRIEND, key_of("two")),
            carriers.to_channel(TEST, b"end", 5, carriers.PUBLIC_KEY),
        ]
        for raws in packets:
            for raw in raws:
                h.radio.hear(raw)

        async def got(ws: aiohttp.ClientWebSocketResponse) -> list[tuple[str, bytes]]:
            seen: list[tuple[str, bytes]] = []
            while not seen or seen[-1][1] != b"end":
                event = await ws.receive_json(timeout=5)
                assert (event["type"], event["kind"]) == ("data", "test")
                seen.append((event["via"], base64.b64decode(event["data"])))
            return seen

        assert await got(bot) == [("public", b"p"), ("channel", b"f"), ("public", b"end")]
        assert await got(two) == [("public", b"p"), ("node", b"n"), ("public", b"end")]

    run(tmp_path, body)


def test_ac5_ac11_a_message_goes_to_that_app_only_once_subscribed(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        bot, two = await h.events("messages"), await h.events("messages", app="two")
        h.text("bot", "for bot")
        event = await bot.receive_json(timeout=5)
        assert (event["type"], event["text"]) == ("message", "for bot")
        assert (event["from"], event["name"]) == (FRIEND_KEY.hex(), "Friend")
        h.text("two", "for two")
        assert (await two.receive_json(timeout=5))["text"] == "for two"
        await bot.send_json({"unsubscribe": ["messages"]})
        assert (await bot.receive_json(timeout=5))["topics"] == []

    run(tmp_path, body)


def test_two_apps_on_one_channel_both_get_each_message(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        for app in SEEDS:
            assert (await h.call("POST", "/v1/channels", {"name": "#t"}, app=app))[0] == 200
        bot, two = await h.events("channel:#t"), await h.events("channel:#t", app="two")
        from openhop_core.protocol.packet_builder import PacketBuilder

        secret = bytes.fromhex(app_server.hashtag_key("#t"))
        packet = PacketBuilder.create_group_datagram(
            group_name="#t",
            local_identity=FRIEND,
            message="all: hear",
            sender_name="Friend",
            channels_config=[{"name": "#t", "secret": secret + bytes(16)}],
        )
        h.radio.hear(packet.write_to())
        for ws in (bot, two):
            event = await ws.receive_json(timeout=5)
            assert (event["type"], event["channel"]) == ("channel", "#t")
            assert (event["sender"], event["text"]) == ("Friend", "all: hear")

    run(tmp_path, body)


def test_messages_wait_for_an_absent_app_up_to_a_limit(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        app = h.apps["bot"]
        for n in range(MAX_HELD + 2):
            h.text("bot", f"m{n}")
            await until(lambda: app.activity()["held"] + app.activity()["dropped"] > n)  # noqa: B023
        assert app.activity()["dropped"] == 2
        ws = await h.events()
        await ws.send_json({"subscribe": ["messages"]})
        assert (await ws.receive_json(timeout=5))["type"] == "subscribed"
        texts = [(await ws.receive_json(timeout=5))["text"] for _ in range(MAX_HELD)]
        assert texts == [f"m{n}" for n in range(2, MAX_HELD + 2)]
        assert app.activity()["held"] == 0

    run(tmp_path, body)


def test_ac6_airtime_and_roles_but_nothing_private(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        status, reply = await h.call("GET", "/v1/status")
        assert status == 200
        assert reply["api"] == 1
        assert reply["app"]["key"] == key_of("bot").hex()
        assert reply["airtime"]["limit_s"] == 360.0
        assert reply["roles"] == [{"name": "bot", "state": "running"}]
        assert (await h.call("GET", "/v1/map"))[0] == 404
        h.host.mesh_map = lambda: {"version": 1, "nodes": [], "links": []}
        assert (await h.call("GET", "/v1/map"))[1]["version"] == 1

    run(tmp_path, body)


def test_ac7_an_app_that_stops_reading_is_cut_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("banshee_v.app_role.MAX_BACKLOG", 5)

    async def body(h: Host) -> None:
        ws = await h.events("data:test")
        for n in range(20):  # All at once: the app gets no turn to read.
            h.radio.hear(carriers.to_channel(TEST, b"x", n, carriers.PUBLIC_KEY)[0])
        await until(lambda: not h.apps["bot"].activity()["connected"])
        assert "fell behind" in caplog.text
        await ws.close()
        assert h.manager.running("bot") and h.manager.running("other")
        assert (await h.call("GET", "/v1/status"))[0] == 200

    run(tmp_path, body)


def test_ac7_a_flood_of_sends_leaves_the_queue_to_others(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        h.radio.send_s = 0.2
        blob = {"kind": "test", "data": base64.b64encode(b"x").decode()}
        many = [asyncio.create_task(h.call("POST", "/v1/data", blob)) for _ in range(15)]
        await until(lambda: h.radio.in_flight)
        assert (await h.manager.send_as("other", b"\x01hello")).sent
        replies = await asyncio.gather(*many)
        refused = [r for status, r in replies if status == 429]
        assert refused and all(r["wait_s"] > 0 for r in refused)
        assert {r["reason"] for r in refused} == {"queue_full"}

    run(tmp_path, body)


def test_ac7_a_flood_of_requests_is_refused(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        replies = [await h.call("GET", "/v1/status") for _ in range(app_server.BURST + 40)]
        late = [r for status, r in replies if status == 429]
        assert late and late[0]["reason"] == "too_many_requests"
        assert (await h.call("GET", "/v1/status", app="two"))[0] == 200

    run(tmp_path, body)


def test_ac7_a_held_bulk_packet_still_counts_against_the_app(tmp_path: Path) -> None:
    class Busy(FakeRadio):
        busy = True

        async def perform_cad(self, timeout: float = 1.0) -> bool:
            return self.busy

    async def body(h: Host) -> None:
        h.switch._listen = ListenRules(max_wait_s=0.01, retry_s=0.005)
        blob = {"kind": "test", "data": base64.b64encode(b"x").decode()}
        results = [(await h.call("POST", "/v1/data", blob))[1] for _ in range(12)]
        assert results[0]["result"] == "held"
        assert results[-1]["reason"] == "queue_full"
        radio.busy = False
        await until(lambda: len(radio.sent) == sum(r["result"] == "held" for r in results))
        assert (await h.call("POST", "/v1/data", blob))[1]["result"] == "sent"
        assert h.manager.health()["bot"]["packets_out"] == len(radio.sent)

    radio = Busy()
    run(tmp_path, body, radio=radio)


def test_ac8_turning_it_off_ends_its_connection(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        ws = await h.events("messages")
        assert h.apps["bot"].activity()["connected"]
        assert h.apps["bot"].activity()["last_active"] is not None
        url = h.url("/v1/status")
        await h.manager.stop("bot")
        assert (await ws.receive(timeout=5)).type in (
            aiohttp.WSMsgType.CLOSE,
            aiohttp.WSMsgType.CLOSED,
            aiohttp.WSMsgType.ERROR,
        )
        with pytest.raises(aiohttp.ClientConnectionError):
            await h.http.get(url)
        assert h.manager.running("two")

    run(tmp_path, body)


def test_a_second_connection_takes_over(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        first = await h.events("data:test")
        second = await h.events("data:test")
        assert (await first.receive(timeout=5)).type != aiohttp.WSMsgType.TEXT
        h.radio.hear(carriers.to_channel(TEST, b"x", 1, carriers.PUBLIC_KEY)[0])
        assert (await second.receive_json(timeout=5))["type"] == "data"

    run(tmp_path, body)


@pytest.mark.parametrize(
    "said", ["{", "[]", '{"subscribe": "messages"}', '{"subscribe": ["nope"]}', "{}"]
)
def test_a_bad_event_request_is_answered_and_the_app_stays(tmp_path: Path, said: str) -> None:
    async def body(h: Host) -> None:
        ws = await h.events()
        await ws.send_str(said)
        assert (await ws.receive_json(timeout=5))["type"] == "error"
        await ws.send_json({"subscribe": ["messages"]})
        assert (await ws.receive_json(timeout=5))["topics"] == ["messages"]

    run(tmp_path, body)


def test_ac9_another_version_is_told_which_are_served(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        for path in ("/v0/status", "/v2/status"):
            status, reply = await h.call("GET", path)
            assert (status, reply["versions"]) == (410, [1])
        assert (await h.call("GET", "/v1/nothing"))[0] == 404
        assert (await h.call("DELETE", "/v1/status"))[0] == 405

    run(tmp_path, body)


def test_channels_are_joined_kept_and_left(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        key = "00112233445566778899aabbccddeeff"
        assert (await h.call("POST", "/v1/channels", {"name": "Club", "key": key}))[0] == 200
        for bad in ({"name": "Club", "key": key}, {"name": "x"}, {"name": "", "key": key}, {}):
            assert (await h.call("POST", "/v1/channels", bad))[0] == 400
        assert (await h.call("GET", "/v1/channels"))[1] == {"channels": ["Club"]}
        await h.manager.restart("bot")
        await until(lambda: h.apps["bot"].listening)
        assert (await h.call("GET", "/v1/channels"))[1] == {"channels": ["Club"]}
        assert (await h.call("DELETE", "/v1/channels/Club"))[0] == 200
        assert (await h.call("DELETE", "/v1/channels/Club"))[0] == 404

    run(tmp_path, body)


def test_ac11_adverts_with_the_marker_at_its_interval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from banshee_v.marker import read_advert

    async def main() -> None:
        now = [1_000_000.0]
        monkeypatch.setattr("banshee_v.app_role.ADVERT_CHECK_S", 0.01)
        radio = FakeRadio()
        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"bot": 0.05})
        switch = RadioSwitch(radio, budget, LORA)

        def role() -> AppRole:
            return AppRole(
                seed=SEEDS["bot"],
                node_name="Bot",
                port=0,
                state_file=tmp_path / "bot.json",
                radio_config=RADIO,
                token=TOKENS["bot"],
                advert_interval_hours=12,
                data_channels=(),
                host=AppHost(),
                wall=lambda: now[0],
            )

        def saved() -> float:
            state = tmp_path / "bot.json"
            return float(json.loads(state.read_text("utf-8"))["advert_at"]) if state.exists() else 0

        manager = RoleManager(switch, {"bot": role()}, stale_after_s=600)
        await switch.start()
        await manager.start_all()
        await until(lambda: len(radio.sent) == 1)
        await until(lambda: saved() == now[0])
        advert = read_advert(radio.sent[0])
        assert advert is not None and advert.marked
        assert (advert.key, advert.name) == (key_of("bot"), "Bot")
        await manager.replace("bot", role())  # A restart is no reason to advert again.
        await asyncio.sleep(0.1)
        assert len(radio.sent) == 1
        now[0] += 12 * 3600
        await until(lambda: len(radio.sent) == 2 and saved() == now[0])
        now[0] -= 30 * 24 * 3600  # The clock set back must not stop them for a month.
        await asyncio.sleep(0.1)
        now[0] += 12 * 3600
        await until(lambda: len(radio.sent) == 3)
        await manager.stop_all()
        await switch.stop()

    asyncio.run(main())


def test_ac10_the_guides_example_works(tmp_path: Path) -> None:
    guide = (Path(__file__).parent.parent / "APP-INTERFACE.md").read_text("utf-8")
    example: dict[str, Any] = {"__name__": "example"}
    exec(guide.split("```python\n")[1].split("```")[0], example)  # noqa: S102 - our own guide.

    async def body(h: Host) -> None:
        await h.meet()
        task = asyncio.create_task(example["main"](h.url(""), TOKENS["bot"]))
        h.text("bot", "hello")
        await until(lambda: 2 in h.sent_kinds())
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(tmp_path, body)


def test_ac1_a_garbled_token_is_refused_like_any_wrong_one(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        app: Any = h.manager.role("bot")
        reader, writer = await asyncio.open_connection(*app.listening)
        writer.write(
            b"GET /v1/status HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer \xff\xfe\r\n\r\n"
        )
        assert b" 401 " in await reader.readline()
        writer.close()

    run(tmp_path, body)


def test_messages_kept_for_an_app_survive_a_full_stream(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        from banshee_v.app_role import Stream

        app: Any = h.manager.role("bot")
        for n in range(3):
            app._hold({"type": "message", "text": str(n)})
        stream = Stream(lambda: None)
        app.connect(stream)
        stream.topics.add("messages")
        while len(stream.waiting) < MAX_BACKLOG - 1:
            stream.put({"type": "data"})
        app.give_held(stream)  # One fits; the next cuts the app off.
        app.disconnect(stream)
        assert [event["text"] for event in app._held] == ["0", "1", "2"]

    run(tmp_path, body)


def test_contacts_outlast_a_restart_so_messages_still_open(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        await h.manager.restart("bot")
        await until(lambda: h.apps["bot"].listening)
        assert h.apps["bot"].contacts() == [{"name": "Friend", "key": FRIEND_KEY.hex()}]
        h.text("bot", "still here")
        await until(lambda: h.apps["bot"].activity()["held"] == 1)

    run(tmp_path, body)


def test_a_location_goes_out_in_adverts_and_outlasts_a_restart(tmp_path: Path) -> None:
    from banshee_v.control import Control
    from banshee_v.marker import read_advert
    from banshee_v.settings import load_settings
    from banshee_v.settings_file import SettingsFile
    from banshee_v.web.console import Console
    from test_settings_keys import GOOD, write

    app = """[[roles]]
name = "bot"
kind = "app"
share = 0.01
key_file = "bot.key"
token_file = "bot.token"
state_file = "bot.json"
node_name = "bot node"
port = 5019
advert_interval_hours = 0
"""
    path = write(tmp_path, GOOD + app)

    async def body(h: Host) -> None:
        settings = load_settings(path)
        control = Control(SettingsFile(path), settings, lambda _: {})
        control.attach(h.manager, h.switch.budget, settings)
        console = Console(h.manager, settings, airtime_used_s=lambda: 0.0, control=control)

        def shown() -> Any:
            return next(r["location"] for r in console.snapshot()["roles"] if r["name"] == "bot")

        async def advertised() -> tuple[float, float] | None:
            h.radio.sent.clear()
            result = await h.apps["bot"].advert(True)
            assert result is not None and result.accepted
            advert = read_advert(h.radio.sent[-1])
            assert advert is not None and advert.key == key_of("bot")
            return advert.location

        assert shown() is None and await advertised() is None  # Off until it is set.
        await control.set_location("bot", (51.5, -0.12))
        assert shown() == [51.5, -0.12] and await advertised() == (51.5, -0.12)
        await h.manager.restart("bot")
        await until(lambda: h.apps["bot"].listening)
        assert shown() == [51.5, -0.12] and await advertised() == (51.5, -0.12)
        await control.set_location("bot", None)
        assert shown() is None and await advertised() is None

    run(tmp_path, body)


# Item 20: compact data (docs: APP-INTERFACE.md, "Readings, positions and statuses").


def compact_from(who: bytes, body: dict[str, Any]) -> bytes:
    return compact.pack(compact.from_json(who[:2], body))


def test_compact_goes_as_json_and_another_app_here_reads_it(tmp_path: Path) -> None:
    """Item 20 AC2, AC13: packed, sent on the radio, and read back from the packet sent."""

    async def body(h: Host) -> None:
        h.data.channels.add("Family")
        h.apps["two"]._data_channels = frozenset({"Family"})
        bot, two = await h.events("data:compact"), await h.events("data:compact", app="two")
        said = {
            "kind": "compact",
            "position": {"latitude": 0, "longitude": 0},
            "status": "arrived",
            "readings": {"temperature": 21.5},
        }
        status, reply = await h.call("POST", "/v1/data", {**said, "channel": "Family"})
        assert (status, reply) == (200, {"result": "sent", "pieces": 1, "of": 1})
        assert len(h.radio.sent) == 1
        h.radio.hear(h.radio.sent[0])  # A repeater passes it on: given once all the same.
        status, _ = await h.call(
            "POST", "/v1/data", {"kind": "compact", "status": "ok", "to": key_of("two").hex()}
        )
        assert status == 200
        event = await two.receive_json(timeout=5)
        assert event == {
            "type": "data",
            "kind": "compact",
            "via": "channel",
            "channel": "Family",
            "from": None,
            "sender": key_of("bot")[:2].hex(),
            "name": event["name"],
            "shared": False,
            "position": {"latitude": 0, "longitude": 0},
            "status": "arrived",
            "readings": {"temperature": 21.5},
            "units": {"temperature": "\u00b0C"},
        }
        event = await two.receive_json(timeout=5)
        assert (event["via"], event["status"]) == ("node", "ok")
        assert event["from"] == key_of("bot").hex()
        assert h.data.snapshot()["received"] == 0  # Only what came off the air is counted.
        with pytest.raises(asyncio.TimeoutError):  # An app does not hear itself.
            await bot.receive_json(timeout=0.2)

    run(tmp_path, body)


def test_apps_here_hear_only_the_data_channels_they_may_use(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        h.data.channels.add("Family")  # The bot's only.
        two = await h.events("data:compact", "data:test", app="two")
        said = {"kind": "compact", "status": "ok", "channel": "Family"}
        assert (await h.call("POST", "/v1/data", said))[0] == 200
        blob = base64.b64encode(b"end").decode()
        assert (await h.call("POST", "/v1/data", {"kind": "test", "data": blob}))[0] == 200
        assert (await two.receive_json(timeout=5))["kind"] == "test"

    run(tmp_path, body)


def test_compact_may_go_as_chat_but_is_bulk_and_never_public(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        h.data.channels.add("Family")
        went: list[Any] = []
        send = h.manager.send_as

        async def noted(role: str, raw: bytes, klass: Any = None) -> Any:
            went.append(klass)
            return await send(role, raw, klass)

        h.data.attach(noted)
        said = {"kind": "compact", "status": "ok"}
        for more in ({}, {"class": "chat"}):
            assert (await h.call("POST", "/v1/data", {**said, **more, "channel": "Family"}))[
                0
            ] == 200
        assert went == [BULK, CHAT]
        for bad in (
            said,  # The public channel: anyone could read where it is.
            {**said, "channel": "Family", "class": "urgent"},
            {"kind": "compact", "channel": "Family"},
            {"kind": "compact", "channel": "Family", "data": "aGk="},
            {**said, "channel": "Family", "data": "aGk="},
            {"kind": "compact", "channel": "Family", "readings": {"temperature": None}},
            {"kind": "compact", "channel": "Family", "readings": {"temperature": 1e9}},
            {**said, "channel": "Family", "only_if_changed": {"temperature": 0}},
        ):
            status, reply = await h.call("POST", "/v1/data", bad)
            assert status == 400 and reply["error"], bad
        assert len(h.radio.sent) == 2

    run(tmp_path, body)


def test_a_note_goes_as_text_compressed_and_another_app_here_reads_it(tmp_path: Path) -> None:
    """Item 20 AC11."""

    async def body(h: Host) -> None:
        h.data.channels.add("Family")
        h.apps["two"]._data_channels = frozenset({"Family"})
        two = await h.events("data:note", app="two")
        text = "The road is flooded near the bridge"
        said = {"kind": "note", "text": text}
        status, reply = await h.call("POST", "/v1/data", {**said, "channel": "Family"})
        assert (status, reply) == (200, {"result": "sent", "pieces": 1, "of": 1})
        assert len(h.radio.sent[0]) == 37  # Uncompressed it is 53.
        event = await two.receive_json(timeout=5)
        assert event == {
            "type": "data",
            "kind": "note",
            "via": "channel",
            "channel": "Family",
            "from": None,
            "sender": key_of("bot")[:2].hex(),
            "name": event["name"],
            "shared": False,
            "text": text,
        }
        more = {"text": "\u6211", "to": key_of("two").hex(), "class": "chat"}
        assert (await h.call("POST", "/v1/data", {**said, **more}))[0] == 200
        event = await two.receive_json(timeout=5)
        assert (event["via"], event["text"]) == ("node", "\u6211")
        assert event["from"] == key_of("bot").hex()
        went = len(h.radio.sent)
        for bad in (
            said,  # The public channel.
            {"kind": "note", "channel": "Family"},
            {**said, "channel": "Family", "text": ""},
            {**said, "channel": "Family", "text": 3},
            {**said, "channel": "Family", "text": "a" * 1001},
            {**said, "channel": "Family", "data": "aGk="},
        ):
            status, reply = await h.call("POST", "/v1/data", bad)
            assert status == 400 and reply["error"], bad
        assert len(h.radio.sent) == went

    run(tmp_path, body)


def test_a_reading_that_has_not_changed_is_not_sent(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        h.data.channels.add("Family")

        async def offer(**readings: float) -> dict[str, Any]:
            status, reply = await h.call(
                "POST",
                "/v1/data",
                {
                    "kind": "compact",
                    "channel": "Family",
                    "readings": readings,
                    "only_if_changed": {"temperature": 0.5, "humidity": 2},
                },
            )
            assert status == 200
            return reply

        assert "unchanged" not in await offer(temperature=20, humidity=50)
        assert await offer(temperature=20.4, humidity=51) == {
            "result": "unchanged",
            "unchanged": ["temperature", "humidity"],
        }
        assert len(h.radio.sent) == 1
        reply = await offer(temperature=20.5, humidity=51)
        assert (reply["result"], reply["unchanged"]) == ("sent", ["humidity"])
        assert len(h.radio.sent) == 2
        # Off and on again: the first is always sent.
        await h.manager.stop("bot")
        await h.manager.start("bot")
        await until(lambda: h.apps["bot"].listening)
        assert (await offer(temperature=20.5))["result"] == "sent"

    run(tmp_path, body)


def test_one_held_or_refused_is_not_taken_as_sent(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        h.data.channels.add("Family")
        results = [TxResult("held"), TxResult("queue_full"), TxResult("sent")]

        async def send(role: str, raw: bytes, /, klass: Any = None) -> TxResult:
            return results.pop(0)

        h.data.attach(send)
        said = {
            "kind": "compact",
            "channel": "Family",
            "readings": {"count": 3},
            "only_if_changed": {"count": 1},
        }
        got = [(await h.call("POST", "/v1/data", said))[1]["result"] for _ in range(4)]
        assert got == ["held", "refused", "sent", "unchanged"]

    run(tmp_path, body)


def test_a_sender_is_named_only_when_its_two_bytes_fit_one_contact(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        h.data.channels.add("Family")
        bot = await h.events("data:compact")
        key = h.data.channels.key("Family")

        async def heard(number: int) -> dict[str, Any]:
            data = compact_from(FRIEND_KEY, {"status": "ok"})
            h.radio.hear(carriers.to_channel(COMPACT, data, number, key)[0])
            event: dict[str, Any] = await bot.receive_json(timeout=5)
            assert event["sender"] == FRIEND_KEY[:2].hex()
            return event

        first = await heard(1)
        assert (first["name"], first["shared"]) == (None, False)
        await h.meet()
        assert ((await heard(2))["name"]) == "Friend"
        twin = [
            {"name": "Friend", "key": FRIEND_KEY.hex()},
            {"name": "Twin", "key": (FRIEND_KEY[:2] + bytes(30)).hex()},
        ]
        h.apps["bot"].contacts = lambda: twin  # type: ignore[method-assign]
        third = await heard(3)
        assert (third["name"], third["shared"]) == (None, True)

    run(tmp_path, body)


# Item 19, AC1: an app is told when its message was received, and when a node is heard.


def ack(number: str) -> bytes:
    from openhop_core.protocol.packet_builder import PacketBuilder

    packet = PacketBuilder.create_ack_from_bytes(int(number, 16).to_bytes(4, "little"))
    return bytes(packet.write_to())


def advert_of(identity: LocalIdentity, name: str, at: int | None = None) -> bytes:
    from openhop_core.protocol.packet_builder import PacketBuilder

    with pytest.MonkeyPatch.context() as patch:
        if at is not None:
            patch.setattr("openhop_core.protocol.packet_builder.time.time", lambda: at)
        packet = PacketBuilder.create_advert(
            local_identity=identity, name=name, flags=0x81, route_type="direct"
        )
    return bytes(packet.write_to())


async def silent(ws: aiohttp.ClientWebSocketResponse, seconds: float = 0.3) -> bool:
    try:
        event = await ws.receive_json(timeout=seconds)
    except TimeoutError:
        return True
    raise AssertionError(event)


def test_an_app_is_told_when_its_message_was_received(tmp_path: Path) -> None:
    """Against openHop's own answer: the other app's node confirms it, as a phone's would."""

    async def body(h: Host) -> None:
        for app in SEEDS:
            h.radio.hear(advert_of(LocalIdentity(SEEDS[app]), app))
        await until(lambda: all(app.contacts() for app in h.apps.values()))
        bot, two = await h.events("delivered"), await h.events("messages", app="two")
        status, reply = await h.call("POST", "/v1/messages", {"to": "two", "text": "hello"})
        assert (status, reply["result"]) == (200, "sent")
        assert len(bytes.fromhex(reply["id"])) == 4
        assert (await two.receive_json(timeout=5))["text"] == "hello"
        event = await bot.receive_json(timeout=5)
        assert event == {"type": "delivered", "id": reply["id"], "to": key_of("two").hex()}

    run(tmp_path, body)


def test_each_message_has_its_own_id_and_is_confirmed_once(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        other = LocalIdentity(b"\x09" * 32)
        h.radio.hear(advert_of(other, "Other"))
        await until(lambda: len(h.apps["bot"].contacts()) == 2)
        ws = await h.events("delivered")
        ids = {}
        for to in ("Friend", "Other"):  # The same text within the same second.
            ids[to] = (await h.call("POST", "/v1/messages", {"to": to, "text": "same"}))[1]["id"]
        assert ids["Friend"] != ids["Other"]
        h.radio.hear(ack("01020304"))  # Someone else's.
        h.radio.hear(ack(ids["Other"]))
        event = await ws.receive_json(timeout=5)
        assert (event["id"], event["to"]) == (ids["Other"], bytes(other.get_public_key()).hex())
        h.radio.hear(ack(ids["Other"]))
        assert await silent(ws)
        h.radio.hear(ack(ids["Friend"]))
        assert (await ws.receive_json(timeout=5))["to"] == FRIEND_KEY.hex()

    run(tmp_path, body)


def test_channel_messages_and_refused_ones_have_no_id(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        await h.call("POST", "/v1/channels", {"name": "#t"})
        assert "id" not in (await h.call("POST", "/v1/messages", {"channel": "#t", "text": "x"}))[1]
        h.radio.fail_next = True
        status, reply = await h.call("POST", "/v1/messages", {"to": "Friend", "text": "x"})
        assert status == 503 and "id" not in reply

    run(tmp_path, body)


def test_refused_messages_do_not_push_out_one_still_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        ws = await h.events("delivered")
        first = (await h.call("POST", "/v1/messages", {"to": "Friend", "text": "keep"}))[1]["id"]
        app = h.apps["bot"]
        assert app._radio is not None

        async def refuse(*_: Any, **__: Any) -> None:
            app._radio.last_result = TxResult("over_budget", wait_s=5)  # type: ignore[union-attr]

        monkeypatch.setattr(app._radio, "send", refuse)
        for n in range(70):  # openHop remembers 64.
            result, number = await app.send_text(f"no {n}", to="Friend", channel=None)
            assert not result.accepted and number is None
        h.radio.hear(ack(first))
        assert (await ws.receive_json(timeout=5))["id"] == first

    run(tmp_path, body)


def test_a_message_held_for_a_quiet_channel_can_still_be_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        ws = await h.events("delivered")
        app = h.apps["bot"]
        assert app._radio is not None

        async def hold(*_: Any, **__: Any) -> None:
            app._radio.last_result = TxResult("held")  # type: ignore[union-attr]

        monkeypatch.setattr(app._radio, "send", hold)
        reply = (await h.call("POST", "/v1/messages", {"to": "Friend", "text": "x"}))[1]
        assert reply["result"] == "held"
        h.radio.hear(ack(reply["id"]))
        assert (await ws.receive_json(timeout=5))["id"] == reply["id"]

    run(tmp_path, body)


def test_an_app_hears_adverts_once_subscribed(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        ws, quiet = await h.events("adverts"), await h.events("messages", app="two")
        now = int(time.time())
        h.radio.hear(advert_of(FRIEND, "Friend", now - 50))
        assert await ws.receive_json(timeout=5) == {
            "type": "advert",
            "from": FRIEND_KEY.hex(),
            "name": "Friend",
        }
        h.radio.hear(advert_of(FRIEND, "Old", now - 100))  # Older: a copy played back.
        assert await silent(ws)
        h.radio.hear(advert_of(FRIEND, "Renamed", now))  # Known already, and still told.
        assert (await ws.receive_json(timeout=5))["name"] == "Renamed"
        assert await silent(quiet, 0.05)

    run(tmp_path, body)


def test_delivered_and_adverts_do_not_wait_for_an_absent_app(tmp_path: Path) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        number = (await h.call("POST", "/v1/messages", {"to": "Friend", "text": "x"}))[1]["id"]
        h.radio.hear(ack(number))
        await until(lambda: not h.apps["bot"]._awaited)
        ws = await h.events("messages", "delivered", "adverts")
        assert await silent(ws)
        assert h.apps["bot"].activity()["held"] == 0

    run(tmp_path, body)
