"""Item 28: direct messages between banshee-v chat nodes go compressed, plain if that fails."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from openhop_core.protocol.crypto import CryptoUtils
from openhop_core.protocol.identity import Identity, LocalIdentity
from openhop_core.protocol.packet import Packet

from banshee_v import known_paths, packed_chat, text_model
from banshee_v.data_link import DataLink
from banshee_v.known_paths import KnownPaths
from banshee_v.packed_chat import HOLD_S, PACKED, PackedPeers, pack, unpack
from banshee_v.savings import DAY_S
from fake_radio import FakeRadio
from test_app_role import FRIEND, FRIEND_KEY, SEEDS, Host, ack, advert_of, key_of, until
from test_app_role import run as run_host

TEXT = "Running late, be there in about twenty minutes"
SHORT = "On my way"  # One cipher block either way.


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(known_paths, "wait_s", lambda *_: 0.3)


def run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: Callable[[Host], Awaitable[None]],
    runs_banshee: Callable[[bytes], bool] = lambda _key: True,
    **more: Any,
) -> None:
    real = Host.__init__

    def init(self: Host, *args: Any, **kwargs: Any) -> None:
        real(self, *args, **kwargs)
        self.data._airtime_s = lambda size: size / 100
        self.host.packed = PackedPeers(
            runs_banshee, saved=self.data.chat_saved, read=self.data.chat_read
        )

    monkeypatch.setattr(Host, "__init__", init)
    run_host(tmp_path, body, share=0.04, **more)


def texts(h: Host, reader: LocalIdentity = FRIEND, sender: str = "bot") -> list[tuple[int, bytes]]:
    """Each direct message sent: its text type and what follows the flags."""
    found = []
    for raw in h.radio.sent:
        packet = Packet()
        packet.read_from(raw)
        if int(packet.get_payload_type()) == 2:
            secret = Identity(key_of(sender)).calc_shared_secret(reader.get_private_key())
            opened = CryptoUtils.mac_then_decrypt(secret[:16], secret, bytes(packet.payload[2:]))
            found.append((opened[4] >> 2, bytes(opened[5:])))
    return found


def types(h: Host) -> list[int]:
    return [kind for kind, _ in texts(h)]


async def send(h: Host, text: str = TEXT, to: str = "Friend") -> str:
    status, reply = await h.call("POST", "/v1/messages", {"to": to, "text": text})
    assert status == 200 and reply["result"] == "sent", reply
    return str(reply["id"])


async def both_meet(h: Host) -> None:
    for name in SEEDS:
        h.radio.hear(advert_of(LocalIdentity(SEEDS[name]), name.title(), int(time.time())))
    await until(lambda: h.apps["bot"].contacts() and h.apps["two"].contacts())


def peers(h: Host) -> PackedPeers:
    assert h.host.packed is not None
    return h.host.packed


# The packing.


def test_ac1_only_when_it_takes_fewer_blocks() -> None:
    assert pack("ok") is None and pack(SHORT) is None and pack("") is None
    assert (
        pack("\u041f\u0440\u0438\u0432\u0435\u0442, \u043a\u0430\u043a \u0434\u0435\u043b\u0430")
        is None
    )
    assert pack("x" * 161) is None and pack("a long one with a zero\0in it") is None
    packed = pack(TEXT)
    assert packed is not None and len(packed) < len(TEXT) / 2


@pytest.mark.parametrize("zeros", range(17))
def test_ac2_the_ciphers_zeros_change_nothing(zeros: int) -> None:
    for text in text_model.samples(1)[:200]:
        packed = text_model.squeeze(1, text.encode())
        if len(text.encode()) <= 160:
            assert unpack(packed + bytes(zeros)) == text.encode()


def test_ac7_what_no_text_packs_to_is_refused() -> None:
    endless = text_model.squeeze(1, b"\xff" * 200)
    with pytest.raises(text_model.ModelError):
        unpack(endless)
    with pytest.raises(text_model.ModelError):
        unpack(text_model.squeeze(1, b""))


# Who may be sent one.


def test_ac5_who_may_be_sent_one() -> None:
    now = [0.0]
    who = PackedPeers(lambda key: key != b"stock", clock=lambda: now[0])
    assert not who.may(b"stock") and who.may(b"a") and not who.proven(b"a")
    who.missed(b"a")
    assert not who.may(b"a")
    now[0] = HOLD_S
    assert who.may(b"a")
    who.works(b"a")
    who.missed(b"a")
    who.missed(b"a")
    assert who.may(b"a") and who.proven(b"a")
    who.works(b"a")
    for _ in range(3):
        assert who.may(b"a")
        who.missed(b"a")
    assert not who.may(b"a") and not who.proven(b"a")
    who.works(b"a")  # It sent us one.
    assert who.may(b"a") and who.proven(b"a")


def test_ac5_only_so_many_are_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(packed_chat, "MAX_NODES", 2)
    who = PackedPeers(lambda _key: True)
    for key in (b"a", b"b", b"c"):
        who.works(key)
    assert [who.proven(key) for key in (b"a", b"b", b"c")] == [False, True, True]


# Over the radio.


def test_ac1_ac2_it_goes_compressed_and_its_confirmation_is_the_messages_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        ws = await h.events("delivered")
        number = await send(h)
        ((kind, packed),) = texts(h)
        assert kind == PACKED and unpack(packed) == TEXT.encode()
        assert h.data.savings.snapshot(DAY_S)["chat_sent"] == 0  # Not confirmed yet.
        h.radio.hear(ack(number))
        assert (await ws.receive_json(timeout=5))["id"] == number
        await asyncio.sleep(0.5)
        assert types(h) == [PACKED]
        saved = h.data.savings.snapshot(DAY_S)
        assert (saved["chat_sent"], saved["bytes"]) == (1, 32) and saved["airtime_s"] > 0
        assert peers(h).proven(FRIEND_KEY)

    run(tmp_path, monkeypatch, body)


def test_ac2_ac8_another_of_ours_reads_it_and_no_text_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(h: Host) -> None:
        await both_meet(h)
        mine, theirs = await h.events("delivered"), await h.events("messages", app="two")
        number = await send(h, to="Two")
        got = await theirs.receive_json(timeout=5)
        assert (got["text"], got["name"]) == (TEXT, "Bot")
        assert (await mine.receive_json(timeout=5))["id"] == number
        await asyncio.sleep(0.5)
        assert [k for k, _ in texts(h, LocalIdentity(SEEDS["two"]))] == [PACKED]
        saved = h.data.savings.snapshot(DAY_S)
        assert (saved["chat_sent"], saved["chat_heard"]) == (1, 0)
        assert peers(h).proven(key_of("bot")) and peers(h).proven(key_of("two"))

    monkeypatch.setattr(known_paths, "wait_s", lambda *_: 2.0)  # It takes a moment to confirm.
    with caplog.at_level(logging.INFO, "banshee_v"):
        run(tmp_path, monkeypatch, body)
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("banshee_v")]
    assert not any(TEXT in line for line in ours)


def packed_from_friend(body: bytes, flags: int = PACKED << 2) -> bytes:
    """The friend's direct message to the app's node, with this in place of its text."""
    from openhop_core.companion.contact_store import ContactProxy
    from openhop_core.companion.models import Contact
    from openhop_core.protocol.packet_builder import PacketBuilder

    contact = ContactProxy(Contact(public_key=key_of("bot"), name="bot", out_path_len=0))
    packet, _ = PacketBuilder.create_text_message(
        contact=contact, local_identity=FRIEND, message="x", message_type="direct"
    )
    inside = int(time.time()).to_bytes(4, "little") + bytes([flags]) + body
    payload, *_ = PacketBuilder._create_encrypted_payload(contact, FRIEND, inside)
    packet.payload, packet.payload_len = bytearray(payload), len(payload)
    return bytes(packet.write_to())


def test_ac2_ac7_one_off_the_air_is_read_and_confirmed_and_a_bad_one_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        ws = await h.events("messages")
        h.radio.hear(packed_from_friend(text_model.squeeze(1, b"on my way " * 17)))  # Too long.
        h.radio.hear(packed_from_friend(b"", flags=61 << 2))  # A type nobody knows.
        await asyncio.sleep(0.5)
        assert h.radio.sent == [] and not peers(h).proven(FRIEND_KEY)
        packed = pack(TEXT)
        assert packed is not None
        h.radio.hear(packed_from_friend(packed))
        got = await ws.receive_json(timeout=5)
        assert (got["text"], got["name"]) == (TEXT, "Friend")
        await until(lambda: h.radio.sent)  # Its confirmation.
        assert h.data.savings.snapshot(DAY_S)["chat_heard"] == 1
        assert peers(h).proven(FRIEND_KEY)

    run(tmp_path, monkeypatch, body)


@pytest.mark.parametrize("case", ["stock", "short", "room", "no record"])
def test_ac3_otherwise_it_is_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        companion = h.apps["bot"]._companion
        assert companion is not None
        if case == "room":
            companion.contacts.get_by_key(FRIEND_KEY).adv_type = 3
        if case == "no record":
            companion.packed = None
        text = SHORT if case == "short" else TEXT
        await send(h, text)
        await asyncio.sleep(0.5)
        ((kind, plain),) = texts(h)
        assert kind == 0 and plain.rstrip(b"\0") == text.encode()

    run(tmp_path, monkeypatch, body, lambda _key: case != "stock")


def test_ac3_a_command_and_a_send_that_waits_are_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        companion = h.apps["bot"]._companion
        assert companion is not None
        await companion.send_text_message(FRIEND_KEY, TEXT, txt_type=1, wait_for_ack=False)
        await companion.send_text_message(FRIEND_KEY, TEXT, attempt=4, wait_for_ack=False)
        assert types(h) == [1, 0]

    run(tmp_path, monkeypatch, body)


def test_ac4_ac5_not_confirmed_it_goes_once_as_plain_text_and_so_do_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        ws = await h.events("delivered")
        number = await send(h)
        await until(lambda: len(types(h)) == 2)
        await asyncio.sleep(0.5)
        assert types(h) == [PACKED, 0]
        assert texts(h)[1][1].rstrip(b"\0") == TEXT.encode()
        h.radio.hear(ack(number))
        assert (await ws.receive_json(timeout=5))["id"] == number
        assert not peers(h).may(FRIEND_KEY)
        assert h.data.savings.snapshot(DAY_S)["chat_sent"] == 0
        await send(h)
        assert types(h) == [PACKED, 0, 0]

    run(tmp_path, monkeypatch, body)


def test_ac4_when_both_arrive_it_is_shown_once_and_both_are_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await both_meet(h)
        theirs = await h.events("messages", app="two")
        companion = h.apps["bot"]._companion
        assert companion is not None

        async def never(_crc: int) -> bool:
            return False

        monkeypatch.setattr(companion, "_try_confirm_send", never)
        await send(h, to="Two")
        two = LocalIdentity(SEEDS["two"])
        await until(lambda: len(texts(h, two)) == 2)
        assert [kind for kind, _ in texts(h, two)] == [PACKED, 0]
        assert (await theirs.receive_json(timeout=5))["text"] == TEXT
        with pytest.raises(asyncio.TimeoutError):
            await theirs.receive_json(timeout=0.7)

    run(tmp_path, monkeypatch, body)


def test_ac5_one_at_a_time_until_it_is_known_to_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        await send(h)
        await send(h)
        assert types(h) == [PACKED, 0]
        peers(h).works(FRIEND_KEY)
        await send(h)
        await send(h)
        assert types(h)[2:] == [PACKED, PACKED]

    run(tmp_path, monkeypatch, body)


def test_ac6_the_phones_own_second_try_is_plain_and_takes_the_place_of_ours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        companion = h.apps["bot"]._companion
        assert companion is not None
        for attempt in (0, 1):
            result = await companion.send_text_message(
                FRIEND_KEY, TEXT, attempt=attempt, wait_for_ack=False, timestamp=1_900_000_000
            )
            assert result.success
        await asyncio.sleep(0.6)
        assert types(h) == [PACKED, 0]

    run(tmp_path, monkeypatch, body)


def test_ac6_another_message_in_the_same_second_is_not_a_second_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        companion = h.apps["bot"]._companion
        assert companion is not None
        for text in (TEXT, f"{TEXT}, sorry"):
            await companion.send_text_message(
                FRIEND_KEY, text, attempt=0, wait_for_ack=False, timestamp=1_900_000_000
            )
        assert types(h) == [PACKED, 0] and peers(h).may(FRIEND_KEY)
        await until(lambda: len(types(h)) == 3)  # The first, as plain text.
        assert texts(h)[2][1].rstrip(b"\0") == TEXT.encode()

    run(tmp_path, monkeypatch, body)


def test_ac4_a_send_refused_or_withdrawn_is_not_followed_by_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        h.radio.fail_next = True
        await h.call("POST", "/v1/messages", {"to": "Friend", "text": TEXT})
        await asyncio.sleep(0.5)
        assert types(h) == [] and peers(h).may(FRIEND_KEY)
        await send(h)
        await h.manager.stop("bot")
        await asyncio.sleep(0.5)
        assert types(h) == [PACKED]

    run(tmp_path, monkeypatch, body)


def test_ac7_one_that_cannot_be_unpacked_is_dropped_and_not_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await both_meet(h)
        theirs = await h.events("messages", app="two")
        monkeypatch.setattr(packed_chat, "pack", lambda _text: b"\0" * 20)
        monkeypatch.setattr(packed_chat, "unpack", broken)
        await send(h, to="Two")
        await until(lambda: len(texts(h, LocalIdentity(SEEDS["two"]))) == 2)  # Then as text.
        assert (await theirs.receive_json(timeout=5))["text"] == TEXT
        assert h.data.savings.snapshot(DAY_S)["chat_heard"] == 0

    def broken(_packed: bytes) -> bytes:
        raise text_model.ModelError("no")

    run(tmp_path, monkeypatch, body)


def test_with_known_path_first_only_one_thing_is_unproven_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(h: Host) -> None:
        await h.meet()
        assert isinstance(h.host.paths, KnownPaths)
        h.routes.heard(advert_of(FRIEND, "Friend", int(time.time())), -90, 7.5)
        await send(h)  # Along the map's route, plain; then flooded.
        await until(lambda: len(types(h)) == 2)
        assert types(h) == [0, 0]
        h.host.paths._failed.clear()
        peers(h).works(FRIEND_KEY)
        await send(h)
        await until(lambda: len(types(h)) == 4)
        await asyncio.sleep(0.5)
        assert types(h)[2:] == [PACKED, 0]
        assert texts(h)[3][1].rstrip(b"\0") == TEXT.encode()  # No second-try mark needed.
        assert peers(h).proven(FRIEND_KEY)

    run(tmp_path, monkeypatch, body, known=True)


def test_a_phones_companion_waits_for_both_and_the_region_code_fits_what_is_sent(
    tmp_path: Path,
) -> None:
    from banshee_v.companion_state import PersistentCompanion

    async def body() -> None:
        radio = FakeRadio()
        me = LocalIdentity(SEEDS["bot"])
        companion = PersistentCompanion(
            radio,
            me,
            node_name="c",
            state_file=tmp_path / "c.json",
            radio_config={"spreading_factor": 8},
            packed=PackedPeers(lambda _key: True),
        )
        await companion.start()
        radio.hear(advert_of(FRIEND, "Friend", int(time.time())))
        await until(lambda: companion.contacts.get_by_key(FRIEND_KEY))
        key = b"\x07" * 16
        companion._flood_transport_key = key
        result = await companion.send_text_message(FRIEND_KEY, TEXT, wait_for_ack=False)
        assert result.success and result.timeout_ms > 10_000
        packet = Packet()
        packet.read_from(radio.sent[-1])
        from openhop_core.protocol.transport_keys import calc_transport_code

        assert packet.has_transport_codes()
        assert packet.transport_codes[0] == calc_transport_code(key, packet)
        await companion.stop()

    asyncio.run(body())


def test_the_service_gives_it_to_companions_and_apps(tmp_path: Path) -> None:
    from banshee_v.app_role import AppHost
    from banshee_v.build import build_roles
    from banshee_v.roles import CompanionRole
    from banshee_v.settings import load_settings
    from test_service import settings_for

    host = AppHost()
    host.packed = PackedPeers(lambda _key: True)
    settings = settings_for(tmp_path)
    settings = settings if not isinstance(settings, Path) else load_settings(settings)
    made = [r for r in build_roles(settings, host).values() if isinstance(r, CompanionRole)]
    assert made and all(role._packed is host.packed for role in made)


def test_our_own_nodes_count_as_banshee(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(h: Host) -> None:
        data: DataLink = h.data
        assert data.is_ours(key_of("two")) and not data.is_ours(FRIEND_KEY)

    run(tmp_path, monkeypatch, body)
