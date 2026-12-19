"""AC13: adverts on request, zero-hop or flood, through the budget, one a minute per role."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from banshee_v.advert import check_node_name, refusal, send_built_advert
from banshee_v.roles import AdvertRefusedError, CompanionRole
from banshee_v.settings import load_settings
from banshee_v.switch import TxResult, VirtualRadio
from test_roles import Clock, run, settle, setup
from test_settings_keys import GOOD, GUEST, write

SEED = bytes(range(32))


class AdvertRole:
    """Runs until cancelled; its advert sends one packet as the role."""

    adverts = True

    def __init__(self) -> None:
        self.radio: VirtualRadio | None = None
        self.floods: list[bool] = []

    async def run(self, radio: VirtualRadio) -> None:
        self.radio = radio
        await asyncio.Event().wait()

    async def advert(self, flood: bool) -> TxResult | None:
        self.floods.append(flood)
        assert self.radio is not None
        await self.radio.send(b"\x11" * 40)
        return self.radio.last_result


def test_an_advert_goes_out_once_a_minute_and_is_timed() -> None:
    async def main() -> None:
        clock = Clock()
        radio, switch, manager, _ = setup(clock)
        role = AdvertRole()
        manager._roles["a"] = role
        await switch.start()
        with pytest.raises(AdvertRefusedError, match="not running"):
            await manager.advert("a", True)
        await manager.start("a")
        await settle()
        await manager.advert("a", False, wall=lambda: 1_000.0)
        assert role.floods == [False]
        assert manager.advert_sent["a"] == 1_000.0
        assert radio.sent[-1] == b"\x11" * 40
        clock.now += 30
        with pytest.raises(AdvertRefusedError, match="one advert a minute; try again in 31 s"):
            await manager.advert("a", True)
        clock.now += 30
        await manager.advert("a", True)
        assert role.floods == [False, True]
        await manager.stop_all()
        await switch.stop()

    run(main)


def test_an_advert_over_the_share_is_refused_with_the_reason() -> None:
    async def main() -> None:
        clock = Clock()
        _, switch, manager, _ = setup(clock)
        role = AdvertRole()
        manager._roles["a"] = role
        await switch.start()
        await manager.start("a")
        await settle()
        # Use up role a's share (4% of an hour), then ask for an advert.
        while switch.budget.request("a", 1.0).allowed:
            pass
        with pytest.raises(AdvertRefusedError, match="airtime share is used up; try again in"):
            await manager.advert("a", True)
        assert "a" not in manager.advert_sent
        await manager.stop_all()
        await switch.stop()

    run(main)


def test_a_role_without_adverts_is_refused() -> None:
    async def main() -> None:
        _, switch, manager, _ = setup(Clock())
        await switch.start()
        await manager.start("a")
        assert not manager.adverts("a")
        with pytest.raises(AdvertRefusedError, match="does not send adverts"):
            await manager.advert("a", True)
        with pytest.raises(KeyError):
            await manager.advert("nobody", True)
        await manager.stop_all()
        await switch.stop()

    run(main)


def test_a_companion_not_on_the_air_sends_nothing(tmp_path: Path) -> None:
    role = CompanionRole(
        seed=SEED,
        node_name="n",
        bind="127.0.0.1",
        port=5000,
        state_file=tmp_path / "s.json",
        radio_config={},
    )
    assert role.adverts
    assert asyncio.run(role.advert(True)) is None


def test_a_built_advert_is_signed_by_the_identity_and_names_it() -> None:
    from openhop_core.protocol.constants import ADVERT_FLAG_IS_ROOM_SERVER, PAYLOAD_TYPE_ADVERT
    from openhop_core.protocol.identity import LocalIdentity
    from openhop_core.protocol.packet import Packet

    class Radio:
        def __init__(self) -> None:
            self.data = b""
            self.last_result: TxResult | None = None

        async def send(self, data: bytes) -> dict[str, float]:
            self.data = data
            self.last_result = TxResult("sent")
            return {}

    radio = Radio()
    result = asyncio.run(
        send_built_advert(radio, SEED, "My Room", ADVERT_FLAG_IS_ROOM_SERVER, flood=False)  # type: ignore[arg-type]
    )
    assert result is not None and result.sent
    packet = Packet()
    assert packet.read_from(radio.data)
    assert packet.get_payload_type() == PAYLOAD_TYPE_ADVERT
    assert packet.payload[:32] == LocalIdentity(SEED).get_public_key()
    assert b"My Room" in packet.payload
    assert asyncio.run(send_built_advert(None, SEED, "x", 0, True)) is None
    assert not packet.payload[100] & 0x10  # No location given, none sent.
    asyncio.run(
        send_built_advert(
            radio,  # type: ignore[arg-type]
            SEED,
            "My Room",
            ADVERT_FLAG_IS_ROOM_SERVER,
            flood=False,
            location=(51.5, -0.12),
        )
    )
    placed = Packet()
    assert placed.read_from(radio.data)
    assert placed.payload[100] & 0x10
    assert int.from_bytes(placed.payload[101:105], "little", signed=True) == 51_500_000


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("", "empty"),
        (" padded", "space"),
        ("x" * 32, "at most 31 bytes"),
        ("💬" * 8, "at most 31 bytes"),
        ("bell\x07", "control"),
    ],
)
def test_bad_node_names_are_refused(name: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        check_node_name(name)


def test_good_node_names_pass() -> None:
    for name in ("Banshee-RS💬", "x" * 31, "a b"):
        assert check_node_name(name) == name


def test_refusals_read_plainly() -> None:
    assert refusal(None) == "the role is not on the air"
    assert refusal(TxResult("over_budget", wait_s=12.2)).endswith("try again in 13 s")
    assert "too small" in refusal(TxResult("never_fits"))
    assert refusal(TxResult("failed")) == "the modem did not send it"


def test_a_guest_may_name_its_node_and_a_bad_name_is_refused(tmp_path: Path) -> None:
    base = GOOD.replace("share = 0.04", "share = 0.03")
    named = GUEST.replace(
        'send_rule = "room_server"', 'send_rule = "room_server"\nnode_name = "My Room"'
    )
    assert load_settings(write(tmp_path, base + named)).roles[-1].node_name == "My Room"
    assert load_settings(write(tmp_path, base + GUEST)).roles[-1].node_name == ""
    bad = named.replace("My Room", "x" * 40)
    with pytest.raises(ValueError, match=r"roles\[2\]\.node_name: node name must be at most 31"):
        load_settings(write(tmp_path, base + bad))


def test_an_advert_held_for_a_quiet_channel_is_accepted() -> None:
    """Item 25 AC4: a held advert goes once the channel clears; the screen is not kept waiting."""

    class HeldRole(AdvertRole):
        async def advert(self, flood: bool) -> TxResult | None:
            self.floods.append(flood)
            return TxResult("held")

    async def main() -> None:
        _, switch, manager, _ = setup(Clock())
        manager._roles["a"] = HeldRole()
        await switch.start()
        await manager.start("a")
        await settle()
        await manager.advert("a", True, wall=lambda: 2_000.0)
        assert manager.advert_sent["a"] == 2_000.0
        await manager.stop_all()
        await switch.stop()

    run(main)


def test_a_dropped_advert_reads_plainly() -> None:
    assert refusal(TxResult("channel_busy")) == "the channel stayed busy; try again"
