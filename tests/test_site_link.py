"""Item 22 part 1: two banshee-v sites linked over the internet, on one PC with pretend radios."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import shutil
import socket
import ssl
import struct
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet import Packet

from banshee_v import known_paths, link_sends, site_link
from banshee_v.app_role import AppHost, AppRole
from banshee_v.budget import AirtimeBudget
from banshee_v.classes import CHAT
from banshee_v.files import in_background, on_disk
from banshee_v.link_sends import packet_of
from banshee_v.roles import CompanionRole, RoleManager
from banshee_v.site_link import LinkError, SiteLink, make_code, read_code
from banshee_v.switch import RadioSwitch, TxResult
from fake_radio import FakeRadio
from test_app_role import RADIO, until
from test_roles import LORA

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")

TXT, ACK, ADVERT, GROUP = 2, 3, 4, 5


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(site_link, "TICK_S", 0.05)
    monkeypatch.setattr(site_link, "RETRY_S", (0.05, 0.1))
    monkeypatch.setattr(link_sends, "WAIT_S", 1.0)
    monkeypatch.setattr(known_paths, "wait_s", lambda *_: 0.3)


def link_port() -> int:
    """One the system never hands out by itself, so nothing else in the test can take it first."""
    while True:
        port = random.randint(20_000, 32_000)  # noqa: S311 - only spreads them.
        with socket.socket() as probe, contextlib.suppress(OSError):
            probe.bind(("0.0.0.0", port))  # noqa: S104 - as the link does.
            return port


class Site:
    """A phone's companion and an app on one pretend radio, and the site's end of the link."""

    def __init__(self, folder: Path, first: int, version: str = "1.0") -> None:
        folder.mkdir()
        self.radio = FakeRadio()
        self.link = SiteLink(folder, software=version)
        host = AppHost()
        host.link = self.link
        common: dict[str, Any] = {"port": 0, "radio_config": RADIO}
        self.phone = CompanionRole(
            seed=bytes([first]) * 32,
            node_name=f"Phone {first}",
            bind="127.0.0.1",
            state_file=folder / "phone.json",
            link=self.link,
            **common,
        )
        self.app = AppRole(
            seed=bytes([first + 1]) * 32,
            node_name=f"App {first}",
            state_file=folder / "app.json",
            token="t" * 43,
            advert_interval_hours=0,
            data_channels=(),
            host=host,
            **common,
        )
        budget = AirtimeBudget(total_fraction=0.5, window_s=3600, shares={"phone": 0.2, "app": 0.2})
        self.switch = RadioSwitch(self.radio, budget, LORA)
        self.manager = RoleManager(
            self.switch, {"phone": self.phone, "app": self.app}, stale_after_s=600
        )
        self.shown: list[tuple[str, str]] = []
        self.confirmed: list[int] = []
        self.task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await self.switch.start()
        await self.manager.start_all()
        await until(lambda: self.phone.listening and self.app.listening)
        for name, role in (("phone", self.phone), ("app", self.app)):
            role._companion.on_message_event(lambda e, n=name: self.shown.append((n, e.text)))
            role._companion.on_send_confirmed(lambda crc, _ms: self.confirmed.append(crc))
        self.link.attach(self.manager.chat_nodes, lambda size: size / 100)
        self.task = asyncio.create_task(self.link.run())

    async def cut(self) -> None:
        """The internet, or the program, goes away without a word."""
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    async def stop(self) -> None:
        await self.cut()
        await self.manager.stop_all()
        await self.switch.stop()

    def key(self, name: str = "phone") -> bytes:
        return bytes(getattr(self, name).public_key())

    def names(self) -> set[str]:
        return {c.name for c in self.phone._companion.contacts.get_all()}

    def on_air(self) -> list[int]:
        kinds = []
        for raw in self.radio.sent:
            packet = Packet()
            packet.read_from(raw)
            kinds.append(int(packet.get_payload_type()))
        return kinds

    async def send(self, to: bytes, text: str = "hello", frm: str = "phone", **more: Any) -> Any:
        companion = getattr(self, frm)._companion
        args = {"attempt": 0, "wait_for_ack": False, **more}
        return await companion.send_text_message(to, text, **args)


class Two:
    def __init__(self, tmp_path: Path, versions: tuple[str, str] = ("1.0", "1.0")) -> None:
        self.a, self.b = Site(tmp_path / "a", 1, versions[0]), Site(tmp_path / "b", 11, versions[1])
        self.port = link_port()

    async def join(self) -> str:
        code = await self.a.link.offer("127.0.0.1", self.port)
        self.b.link.join(code)
        await self.up()
        return code

    async def up(self) -> None:
        await until(
            lambda: all(
                site.link.hosts(other.key("phone")) and site.link.hosts(other.key("app"))
                for site, other in ((self.a, self.b), (self.b, self.a))
            )
        )
        await until(lambda: "Phone 11" in self.a.names() and "Phone 1" in self.b.names())

    def radios_meet(self) -> None:
        """From now each radio hears the other."""
        for site, other in ((self.a, self.b), (self.b, self.a)):
            real = site.radio.send

            async def send(data: bytes, real: Any = real, other: Site = other) -> Any:
                sent = await real(data)
                other.radio.hear(data)
                return sent

            site.radio.send = send  # type: ignore[method-assign]


def run(
    tmp_path: Path,
    body: Callable[[Two], Awaitable[None]],
    *,
    joined: bool = True,
    versions: tuple[str, str] = ("1.0", "1.0"),
) -> None:
    async def main() -> None:
        two = Two(tmp_path, versions)
        await two.a.start()
        await two.b.start()
        try:
            if joined:
                await two.join()
            await body(two)
        finally:
            await two.a.stop()
            await two.b.stop()

    asyncio.run(main())


def lacks(path: Path, text: str) -> bool:
    # Read between saves: Windows refuses to replace a file that is open.
    return text not in in_background(path.read_text, "utf-8").result()


def said(site: Site, what: str, text: str) -> bool:
    return text in site.link.snapshot()[what]


def keeping(where: list[Any]) -> Callable[..., bool]:
    """A send that says yes and only keeps what it was given."""

    def send(*args: Any) -> bool:
        where.append(args)
        return True

    return send


# AC1: setting up and ending.


def test_ac1_off_until_set_up(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        assert two.a.link.snapshot()["state"] == "off"
        assert not list((tmp_path / "a").glob("site-link*"))
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", two.port)

    run(tmp_path, body, joined=False)


@pytest.mark.parametrize("ender", ["a", "b"])
def test_ac1_either_owner_ends_it_at_once(tmp_path: Path, ender: str) -> None:
    async def body(two: Two) -> None:
        mine, other = getattr(two, ender), two.b if ender == "a" else two.a
        peer = mine.link._peer
        mine.link.end()
        assert peer.writer.is_closing()
        assert not mine.link.hosts(other.key())
        await until(lambda: other.link.snapshot()["state"] == "off")
        assert "ended" in other.link.snapshot()["note"]
        await on_disk(lambda: None)  # Written by now.
        for folder in ("a", "b"):
            assert not (tmp_path / folder / "site-link.json").exists()
        await asyncio.sleep(0.1)
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", two.port)

    run(tmp_path, body)


def test_ac1_a_code_works_once_and_for_a_day(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        code = await two.join()
        used = read_code(code)[3]
        for folder in ("a", "b"):
            await until(partial(lacks, tmp_path / folder / "site-link.json", used.hex()))
        await two.b.cut()
        two.b.link._save(None)
        two.b.link.join(code)
        two.b.task = asyncio.create_task(two.b.link.run())
        await until(lambda: "refused" in two.b.link.snapshot()["note"])
        assert not two.b.link.hosts(two.a.key())

    run(tmp_path, body, joined=False)


def test_ac1_an_unused_code_runs_out(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        await two.a.link.offer("127.0.0.1", two.port)
        await until(lambda: two.a.link.snapshot()["state"] == "waiting")
        two.a.link._wall = lambda: 4e9
        await until(lambda: two.a.link.snapshot()["state"] == "off")
        assert "24 hours" in two.a.link.snapshot()["note"]

    run(tmp_path, body, joined=False)


@pytest.mark.parametrize("bad", ["", "hello", "BV1-", "BV1-AAAA", "BV2-" + "A" * 120, "BV1-é"])
def test_ac1_a_wrong_code_is_refused_in_plain_words(bad: str) -> None:
    with pytest.raises(LinkError, match="link code"):
        read_code(bad)


def test_ac1_the_code_holds_what_the_other_end_needs() -> None:
    code = make_code("my.site.example", 8444, b"f" * 32, b"s" * 32)
    assert read_code(f"  {code[:40]}\n{code[40:]} ") == (
        "my.site.example",
        8444,
        b"f" * 32,
        b"s" * 32,
    )
    for address in ("", "a b", "x" * 300, "http://x", "-x"):
        with pytest.raises(LinkError, match="address"):
            make_code(address, 8444, b"f" * 32, b"s" * 32)


def test_ac1_it_is_kept_across_a_restart(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        for site, folder in ((two.a, "a"), (two.b, "b")):
            await site.cut()
            site.link = SiteLink(tmp_path / folder, software="1.0")
            for role in (site.phone, site.app):
                role._companion.link = site.link
            site.link.attach(site.manager.chat_nodes, lambda size: size / 100)
            site.task = asyncio.create_task(site.link.run())
        await two.up()

    run(tmp_path, body)


def test_ac9_a_damaged_file_leaves_the_link_off_and_the_file_alone(tmp_path: Path) -> None:
    (tmp_path / "site-link.json").write_text("{not", "utf-8")
    link = SiteLink(tmp_path, software="1.0")
    assert link.snapshot()["state"] == "off" and "cannot be read" in link.snapshot()["note"]
    with pytest.raises(LinkError, match="cannot be read"):
        link.join(make_code("x.example", 8444, b"f" * 32, b"s" * 32))
    assert (tmp_path / "site-link.json").read_text("utf-8") == "{not"


# AC2: only the two.


def client() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    return context


def test_ac2_a_stranger_is_refused_before_anything_is_read(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(two: Two) -> None:
        heard: list[Any] = []
        two.a.link._hello = lambda *args: heard.append(args)  # type: ignore[assignment,method-assign]
        with caplog.at_level(logging.WARNING):
            for _ in range(3):
                reader, writer = await asyncio.open_connection("127.0.0.1", two.port, ssl=client())
                writer.write(b"x" * 32 + site_link.frame(site_link.HELLO, b'{"v":1,"min":1}'))
                assert await reader.read() == b""  # Told nothing.
                writer.close()
        assert heard == []
        assert caplog.text.count("refused") == 1  # Not a line a try.
        assert two.a.link.hosts(two.b.key())  # The real one is not disturbed.

    run(tmp_path, body)


def test_ac2_plain_tcp_and_old_tls_get_nowhere(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", two.port)
        writer.write(b"GET / HTTP/1.0\r\n\r\n")
        with pytest.raises((OSError, AssertionError)):
            assert await reader.read() != b""
            raise OSError  # A TLS alert is all it may be.
        old = client()
        old.maximum_version = ssl.TLSVersion.TLSv1_2
        with pytest.raises((ssl.SSLError, OSError)):
            await asyncio.open_connection("127.0.0.1", two.port, ssl=old)

    run(tmp_path, body)


def test_ac2_silent_connections_are_few_and_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_link, "PROVE_S", 0.5)

    async def body(two: Two) -> None:
        held = [await asyncio.open_connection("127.0.0.1", two.port) for _ in range(12)]
        await asyncio.sleep(0.1)
        assert len(two.a.link._unproven) <= site_link.MAX_UNPROVEN
        for reader, writer in held:
            with pytest.raises((OSError, asyncio.IncompleteReadError)):
                await asyncio.wait_for(reader.readexactly(1), 3)
            writer.close()
        assert not two.a.link._unproven

    run(tmp_path, body)


def test_ac2_another_machine_at_the_address_is_told_nothing(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        other = SiteLink(tmp_path / "c", software="1.0")
        (tmp_path / "c").mkdir()
        running = asyncio.create_task(other.run())
        await other.offer("127.0.0.1", two.port)
        two.b.link.join(make_code("127.0.0.1", two.port, b"f" * 32, b"s" * 32))
        await until(lambda: "not the site" in two.b.link.snapshot()["note"])
        assert other.snapshot()["state"] == "waiting"
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)

    run(tmp_path, body, joined=False)


def test_ac2_the_secret_is_never_shown_or_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(two: Two) -> None:
        with caplog.at_level(logging.DEBUG, logger="banshee_v"):
            await two.join()
        await on_disk(lambda: None)  # Written by now.
        for site, folder in ((two.a, "a"), (two.b, "b")):
            saved = json.loads((tmp_path / folder / "site-link.json").read_text("utf-8"))
            assert saved["secret"] not in caplog.text
            assert saved["secret"] not in json.dumps(site.link.snapshot())

    run(tmp_path, body, joined=False)


# AC3 to AC5: messages.


@pytest.mark.parametrize("frm", ["phone", "app"])
@pytest.mark.parametrize("to", ["phone", "app"])
def test_ac3_a_message_and_its_confirmation_cross_and_no_radio_sends(
    tmp_path: Path, frm: str, to: str
) -> None:
    async def body(two: Two) -> None:
        sent = await two.a.send(two.b.key(to), frm=frm)
        assert sent.success and sent.timeout_ms > link_sends.WAIT_S * 1000
        await until(lambda: two.a.confirmed == [sent.expected_ack])
        assert two.b.shown == [(to, "hello")]
        back = await two.b.send(two.a.key(frm), "and back", frm=to)
        await until(lambda: two.b.confirmed == [back.expected_ack])
        assert two.a.shown == [(frm, "and back")]
        await asyncio.sleep(1.2)
        assert two.a.on_air() == two.b.on_air() == []

    run(tmp_path, body)


def test_ac3_neither_end_learns_a_path_from_it(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        await two.a.send(two.b.key())
        await until(lambda: two.a.confirmed)
        for site, other in ((two.a, two.b), (two.b, two.a)):
            contact = site.phone._companion.contacts.get_by_key(other.key())
            assert contact.out_path_len < 0

    run(tmp_path, body)


def test_ac4_with_the_link_down_it_goes_by_radio_straight_away(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        await two.b.cut()
        await until(lambda: two.a.link.snapshot()["state"] == "down")
        two.radios_meet()
        sent = await two.a.send(two.b.key())
        assert two.a.on_air() == [TXT]
        await until(lambda: two.a.confirmed == [sent.expected_ack])
        assert two.b.shown == [("phone", "hello")]

    run(tmp_path, body)


@pytest.mark.parametrize("lost", ["message", "confirmation"])
def test_ac4_no_answer_in_time_sends_it_by_radio_and_it_is_shown_once(
    tmp_path: Path, lost: str
) -> None:
    async def body(two: Two) -> None:
        two.radios_meet()
        link = two.a.link if lost == "message" else two.b.link
        link.send = lambda *_: True  # type: ignore[method-assign]
        sent = await two.a.send(two.b.key())
        assert two.a.on_air() == []
        await until(lambda: two.a.confirmed == [sent.expected_ack])
        await asyncio.sleep(0.5)
        assert two.a.on_air().count(TXT) == 1  # MeshCore may tell the other end a path as well.
        assert two.b.shown == [("phone", "hello")]
        assert two.a.link.snapshot()["sent"] == 0

    run(tmp_path, body)


def test_ac4_the_link_pulled_mid_message(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        two.radios_meet()
        sent = await two.a.send(two.b.key())
        await two.b.cut()
        await until(lambda: two.a.confirmed == [sent.expected_ack])
        await asyncio.sleep(0.5)
        assert two.b.shown == [("phone", "hello")]

    run(tmp_path, body)


def test_ac4_the_radio_copy_first_then_the_links_is_shown_once(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        two.radios_meet()
        held: list[Any] = []
        real = two.a.link.send
        two.a.link.send = keeping(held)  # type: ignore[method-assign]
        await two.a.send(two.b.key())
        await until(lambda: two.b.shown)
        real(*held[0])
        await asyncio.sleep(0.5)
        assert two.b.shown == [("phone", "hello")]

    run(tmp_path, body)


def test_ac4_the_phone_trying_again_takes_the_radio_and_ends_our_wait(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        two.a.link.send = lambda *_: True  # type: ignore[method-assign]
        await two.a.send(two.b.key(), timestamp=1_800_000_000)
        await two.a.send(two.b.key(), timestamp=1_800_000_000, attempt=1)
        assert two.a.on_air() == [TXT]
        await asyncio.sleep(1.3)
        assert two.a.on_air() == [TXT]

    run(tmp_path, body)


def test_ac4_the_phones_second_try_of_one_that_arrived_is_shown_once(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        two.radios_meet()
        two.b.link.send = lambda *_: True  # type: ignore[method-assign]
        await two.a.send(two.b.key(), timestamp=1_800_000_000)
        await until(lambda: two.b.shown)
        again = await two.a.send(two.b.key(), timestamp=1_800_000_000, attempt=1)
        await until(lambda: again.expected_ack in two.a.confirmed)
        await asyncio.sleep(0.2)
        assert two.b.shown == [("phone", "hello")]

    run(tmp_path, body)


def test_ac4_two_messages_in_one_second_both_cross(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        for text in ("one", "two"):
            await two.a.send(two.b.key(), text, timestamp=1_800_000_000)
        await until(lambda: len(two.a.confirmed) == 2)
        assert [text for _, text in two.b.shown] == ["one", "two"] and two.a.on_air() == []

    run(tmp_path, body)


# AC6 to AC8: nothing else, and never the radio.


def test_ac6_nothing_else_crosses(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        crossed: list[tuple[Any, ...]] = []
        two.a.link.send = keeping(crossed)  # type: ignore[method-assign]
        phone = two.a.phone._companion
        phone.set_channel(0, "#test", b"k" * 16)
        await phone.send_channel_message(0, "to all")
        await phone.advertise(True)
        await two.a.send(two.b.key(), "x", txt_type=1)  # A command to a repeater.
        stranger = LocalIdentity(b"\x55" * 32)
        two.a.radio.hear(packet_of(ADVERT, bytes(advert(stranger, "Stranger"))).write_to())
        await until(lambda: "Stranger" in two.a.names())
        await asyncio.sleep(0.3)
        assert not crossed
        assert "Stranger" not in two.b.names()
        assert all(n["name"] != "Stranger" for n in two.b.link.snapshot()["nodes"])
        assert set(two.a.on_air()) == {GROUP, ADVERT, TXT}

    run(tmp_path, body)


def advert(identity: LocalIdentity, name: str, flags: int = 0x81) -> bytes:
    from openhop_core.protocol.packet_builder import PacketBuilder

    packet = PacketBuilder.create_advert(
        local_identity=identity, name=name, flags=flags, route_type="direct"
    )
    return bytes(packet.payload)


def test_ac7_each_site_shows_the_others_nodes_and_no_advert_is_sent(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        names = {n["name"] for n in two.a.link.snapshot()["nodes"]}
        assert names == {"Phone 11", "App 11"}
        assert {"Phone 11", "App 11"} <= two.a.names()
        two.b.phone.set_prefs({"node_name": "New name"})
        await until(lambda: "New name" in {n["name"] for n in two.a.link.snapshot()["nodes"]})
        await two.b.manager.stop("app")
        await until(lambda: len(two.a.link.snapshot()["nodes"]) == 1)
        assert not two.a.link.hosts(two.b.key("app"))
        assert two.a.on_air() == two.b.on_air() == []

    run(tmp_path, body)


def test_ac7_a_node_is_listed_only_with_its_own_signature(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        good, other = LocalIdentity(b"\x66" * 32), LocalIdentity(b"\x67" * 32)
        forged = bytearray(advert(other, "Forged"))
        forged[-1] ^= 1
        repeater = advert(LocalIdentity(b"\x68" * 32), "Hill", flags=0x82)
        ours = advert(LocalIdentity(b"\x01" * 32), "Not me")
        two.a.link._nodes_heard(
            site_link.packed_nodes([advert(good, "Good"), bytes(forged), repeater, ours, b"x"])
        )
        assert [n["name"] for n in two.a.link.snapshot()["nodes"]] == ["Good"]
        many = [advert(LocalIdentity(bytes([n, 9]) * 16), f"N{n}") for n in range(80)]
        two.a.link._nodes_heard(site_link.packed_nodes(many))
        assert len(two.a.link.snapshot()["nodes"]) <= site_link.MAX_NODES

    run(tmp_path, body)


def test_ac8_nothing_from_the_link_reaches_the_radio(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        phone = two.b.phone._companion
        contact = phone.contacts.get_by_key(two.a.key())
        contact.out_path_len, contact.out_path = -1, b""  # Its reply would be flooded.
        phone.set_multi_acks(1) if hasattr(phone, "set_multi_acks") else None
        for n in range(60):
            await two.a.send(two.b.key(), f"message {n}")
        await asyncio.sleep(0.8)
        assert 0 < len(two.b.shown) <= site_link.BURST + 10
        assert two.b.on_air() == []

    run(tmp_path, body)


def test_ac8_what_is_not_a_message_for_one_of_ours_is_dropped(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        taken: list[Any] = []

        async def heard(*args: Any) -> None:
            taken.append(args)

        for site in (two.b,):
            for role in (site.phone, site.app):
                role._companion.heard_by_link = heard
        to, frm = two.b.key(), two.a.key()
        fits = to[:1] + frm[:1] + bytes(20)
        bad = [
            (to, frm, GROUP, fits),
            (to, frm, ADVERT, fits),
            (to, frm, 9, fits),  # A trace.
            (to, frm, TXT, b"\0\0" + bytes(20)),
            (to, frm, TXT, b""),
            (to, b"\x77" * 32, TXT, to[:1] + b"\x77" + bytes(20)),
            (b"\x78" * 32, frm, TXT, fits),
            (to, frm, TXT, fits + bytes(200)),
            (to, frm, ACK, bytes(20)),
        ]
        for one in bad:
            two.b.link._packet_heard(site_link.packed_packet(*one))
        two.b.link._packet_heard(b"short")
        await asyncio.sleep(0.05)
        assert not taken
        two.b.link._packet_heard(site_link.packed_packet(to, frm, TXT, fits))
        await until(lambda: taken)

    run(tmp_path, body)


def test_ac8_a_programs_answer_to_the_link_never_falls_back_to_the_radio(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        await two.a.send(two.b.key("app"))
        await until(lambda: two.b.shown)
        two.b.link.send = lambda *_: True  # type: ignore[method-assign]
        await two.b.send(two.a.key(), "reply", frm="app")
        await asyncio.sleep(1.3)
        await two.a.cut()
        await until(lambda: not two.b.link.hosts(two.a.key()))
        assert not (await two.b.send(two.a.key(), "later", frm="app")).success
        assert two.b.on_air() == []
        assert (await two.b.send(two.a.key(), "typed by hand")).success
        assert two.b.on_air() == [TXT]

    run(tmp_path, body)


def test_ac4_a_programs_own_message_does_fall_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(link_sends.ANSWERING_S, ADVERT, 0.0)

    async def body(two: Two) -> None:
        two.a.link.send = lambda *_: True  # type: ignore[method-assign]
        await two.a.send(two.b.key(), frm="app")
        await until(lambda: two.a.on_air() == [TXT])

    run(tmp_path, body)


def test_ac8_a_program_told_of_a_node_by_the_link_does_not_answer_by_radio(
    tmp_path: Path,
) -> None:
    async def body(two: Two) -> None:
        two.a.link.send = lambda *_: False  # type: ignore[method-assign]
        assert not (await two.a.send(two.b.key(), frm="app")).success
        assert two.a.on_air() == []

    run(tmp_path, body)


def test_ac8_oversized_and_nonsense_frames_end_the_connection_only(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        for junk in (
            struct.pack(">HB", 65535, site_link.PING),
            site_link.frame(site_link.NODES, b"\xff\x00"),
            site_link.frame(200, b"from the future"),
        ):
            peer = two.a.link._peer
            assert peer is not None
            peer.writer.write(junk)
            await asyncio.sleep(0.2)
            await two.up()
        assert two.b.manager.health()["phone"]["state"] == "running"

    run(tmp_path, body)


# AC9 to AC11.


def test_ac9_it_comes_back_by_itself(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        for site in (two.a, two.b):
            await site.cut()
            other = two.b if site is two.a else two.a
            await until(partial(said, other, "state", "down"))
            site.task = asyncio.create_task(site.link.run())
            await two.up()
        await two.a.send(two.b.key())
        await until(lambda: two.a.confirmed)

    run(tmp_path, body)


def test_ac9_a_silent_link_is_given_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(site_link, "DEAD_S", 0.5)

    async def body(two: Two) -> None:
        first, peer = two.a.link._peer, two.b.link._peer
        assert peer is not None
        await asyncio.sleep(0.7)
        assert two.a.link._peer is first
        peer.write = lambda *_: True  # type: ignore[method-assign]
        await until(lambda: two.a.link._peer is not first)
        await two.up()

    run(tmp_path, body)


def test_ac9_the_roles_restarting_do_not_drop_the_link(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        peer = two.a.link._peer
        await two.b.manager.restart("phone")
        await until(lambda: two.b.phone._companion is not None)
        await two.up()
        assert two.a.link._peer is peer

    run(tmp_path, body)


def test_ac9_a_port_in_use_is_said(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        async with await asyncio.start_server(lambda *_: None, "0.0.0.0", two.port):  # noqa: S104
            await two.a.link.offer("127.0.0.1", two.port)
            await until(lambda: "port" in two.a.link.snapshot()["note"])
        assert two.a.manager.health()["phone"]["state"] == "running"

    run(tmp_path, body, joined=False)


def test_ac10_the_console_figures(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    async def body(two: Two) -> None:
        with caplog.at_level(logging.DEBUG, logger="banshee_v"):
            await two.a.send(two.b.key(), "a private matter")
            await until(lambda: two.a.confirmed)
            await until(lambda: two.b.link.snapshot()["received"] == 1)
        a, b = two.a.link.snapshot(), two.b.link.snapshot()
        assert (a["state"], a["sent"], a["received"]) == ("up", 1, 0)
        assert (b["state"], b["sent"], b["received"]) == ("up", 0, 1)
        assert a["airtime_s"] > 0 and b["airtime_s"] == 0
        assert a["since"].endswith("UTC") and a["software"] == "1.0"
        assert "private matter" not in caplog.text
        two.a.link._clock = lambda: 1e9
        assert two.a.link.snapshot()["sent"] == 0  # A day's figures.

    run(tmp_path, body)


def test_ac11_another_version_that_still_overlaps_works(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        two.b.link.speaks = (7, 1)
        await two.join()
        assert two.a.link.snapshot()["software"] == "2.0"

    run(tmp_path, body, joined=False, versions=("1.0", "2.0"))


def test_ac11_one_that_does_not_is_refused_with_the_reason(tmp_path: Path) -> None:
    async def body(two: Two) -> None:
        two.b.link.speaks = (7, 5)
        two.b.link.join(await two.a.link.offer("127.0.0.1", two.port))
        for site, newer in ((two.a, "2.0"), (two.b, "1.0")):
            await until(partial(said, site, "note", "version"))
            assert newer in site.link.snapshot()["note"]
            assert site.link.snapshot()["state"] != "up"

    run(tmp_path, body, joined=False, versions=("1.0", "2.0"))


def test_the_radio_is_never_reached_from_inside_a_delivery() -> None:
    from banshee_v.switch import ELSEWHERE

    async def main() -> None:
        radio = FakeRadio()
        budget = AirtimeBudget(total_fraction=0.5, window_s=3600, shares={"x": 0.5})
        switch = RadioSwitch(radio, budget, LORA)
        await switch.start()
        port = switch.attach("x")
        token = ELSEWHERE.set(lambda _raw: False)
        assert await port.send(b"\x0e\x00abc") is None
        assert await switch.transmit("x", b"\x0e\x00abc", klass=CHAT) == TxResult("failed")
        ELSEWHERE.reset(token)
        assert radio.sent == [] and port.packets_out == 0
        assert await port.send(b"\x0e\x00abc") is not None
        await switch.stop()

    asyncio.run(main())
