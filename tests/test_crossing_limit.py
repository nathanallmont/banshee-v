"""Item 34 AC10: what the other site sends here has its own part of the airtime, and no more."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from banshee_v import guest, guest_config, room_passwords, virtual_modem
from banshee_v.airtime import time_on_air_s
from banshee_v.budget import AirtimeBudget
from banshee_v.build import build_roles
from banshee_v.classes import CHAT, URGENT
from banshee_v.settings import load_settings
from banshee_v.switch import RadioSwitch
from banshee_v.virtual_modem import LOCAL_MINUTE_S, VISITING_MINUTE_S, ModemConfig, VirtualModem
from fake_radio import FakeRadio
from test_carry import A, B, Pair, carrying, needs_openssl, quick, raw, settle, text
from test_guest_config import DEPLOY, VALUES, load, save
from test_guest_config import setup as config
from test_repeater_role import add_repeater
from test_repeater_role import setup as with_template
from test_site_link import Two
from test_virtual_modem import LORA

__all__ = ["quick"]
TEXT, ACK, PATH, DIRECT = 2, 3, 8, 2


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def budget(clock: Clock, **more: Any) -> AirtimeBudget:
    shares = {"relay": 0.04, "phone": 0.02}
    return AirtimeBudget(total_fraction=0.10, window_s=100.0, shares=shares, clock=clock, **more)


def allowed(b: AirtimeBudget, visiting: bool, count: int = 40, **more: Any) -> int:
    asked = [b.request("relay", 0.5, visiting=visiting, **more).allowed for _ in range(count)]
    return sum(asked)


# The hour.


def test_ac10_the_other_site_gets_half_the_share_and_never_borrows() -> None:
    clock = Clock()
    b = budget(clock)
    assert allowed(b, True) == 4  # Half of 4 s; the unshared 4 s is not for it.
    assert allowed(b, False) == 12  # This cell's own: the rest of the share, and what is spare.
    clock.now += 101
    assert allowed(b, True) == 4


def test_ac10_it_waits_when_this_cell_has_used_the_share() -> None:
    b = budget(Clock())
    assert allowed(b, False, 8) == 8
    refused = b.request("relay", 0.5, visiting=True)
    assert (refused.allowed, refused.reason) == (False, "over_role_share")
    assert refused.wait_s == pytest.approx(100.0)
    assert b.request("relay", 2.1, visiting=True).reason == "never_fits"


def test_ac10_its_part_follows_the_share_and_other_limits_still_hold() -> None:
    clock = Clock()
    b = budget(clock, source_parts={"relay": 0.25})
    assert allowed(b, True, source=7) == 2  # One node's part of the share.
    assert b.request("relay", 0.5, visiting=True, source=8).allowed
    b.set_shares({"relay": 0.02, "phone": 0.02})
    refused = b.request("relay", 0.5, visiting=True, source=9)
    assert (refused.allowed, refused.reason) == (False, "over_visiting_part")
    assert refused.wait_s is not None and refused.wait_s > 0


# The minute, and its place in the queue.


class Radio:
    packets_in = packets_out = 0
    last_result = None

    def __init__(self) -> None:
        self.sent: list[tuple[bytes, Any, bool]] = []
        self.takes = True

    def set_rx_callback(self, callback: Any) -> None: ...

    async def send(
        self, data: bytes, wanted: Any = None, klass: Any = None, *, visiting: bool = False
    ) -> dict[str, Any] | None:
        if not self.takes:
            return None
        self.sent.append((data, klass, visiting))
        return {}


def modem(radio: Any, clock: Clock, **more: Any) -> VirtualModem:
    setup = ModemConfig(lora=LORA, frequency_hz=869_618_000, tx_power_dbm=10, sync_word=0x12)
    return VirtualModem(
        radio,
        setup,
        token="t",
        port=0,
        minute_s=LOCAL_MINUTE_S,
        carry=lambda packet: packet[:1] == b"o",
        visiting=lambda packet: packet[:1] == b"v",
        clock=clock,
        **more,
    )


async def through(one: VirtualModem, first: bytes, count: int) -> int:
    """How many of these the modem says went."""
    size = 19
    replies = [await one._transmit(first + bytes([n]) * size) for n in range(count)]
    return sum(reply[1] == virtual_modem.TX_DONE for reply in replies)


def most(limit_s: float) -> int:
    return int(limit_s / time_on_air_s(LORA, 20))


def test_ac10_each_has_its_own_minute_and_one_handed_over_costs_nothing() -> None:
    async def body() -> None:
        clock, radio = Clock(), Radio()
        one = modem(radio, clock)
        assert await through(one, b"o", 60) == 60  # Handed over: no airtime, so no limit.
        assert await through(one, b"v", 60) == most(VISITING_MINUTE_S)
        assert await through(one, b"h", 60) == most(LOCAL_MINUTE_S)
        assert await through(one, b"v", 5) == await through(one, b"h", 5) == 0
        clock.now += 61
        assert await through(one, b"v", 5) == await through(one, b"h", 5) == 5

    asyncio.run(body())


def test_ac10_what_was_not_sent_does_not_count() -> None:
    async def body() -> None:
        radio = Radio()
        one = modem(radio, Clock())
        radio.takes = False
        assert await through(one, b"v", 60) == await through(one, b"h", 60) == 0
        radio.takes = True
        assert await through(one, b"v", 5) == await through(one, b"h", 5) == 5

    asyncio.run(body())


def test_ac10_it_is_sent_as_chat_whatever_it_is() -> None:
    async def body() -> None:
        radio = Radio()
        one = modem(radio, Clock())
        await one._transmit(b"v")
        await one._transmit(b"h")
        assert radio.sent == [(b"v", CHAT, True), (b"h", None, False)]

    asyncio.run(body())


def test_ac10_a_room_has_no_minute_of_ours() -> None:
    async def body() -> None:
        setup = ModemConfig(lora=LORA, frequency_hz=869_618_000, tx_power_dbm=10, sync_word=0x12)
        one = VirtualModem(Radio(), setup, token="t", port=0)  # type: ignore[arg-type]
        assert await through(one, b"h", 60) == 60  # The guest program keeps its own.

    asyncio.run(body())


def test_ac10_the_switch_charges_it_to_its_part_and_sends_our_own_urgent_first() -> None:
    async def body() -> None:
        radio = FakeRadio(send_s=0.02)
        b = AirtimeBudget(total_fraction=0.10, window_s=3600.0, shares={"relay": 0.02, "x": 0.02})
        switch = RadioSwitch(radio, b, LORA)
        relay, other = switch.attach("relay"), switch.attach("x")
        await switch.start()
        ours = raw(ACK, b"ours", [b"\x01"], DIRECT)
        theirs = [raw(ACK, bytes([n]) * 4, [b"\x01"], DIRECT) for n in range(3)]
        sends = [asyncio.create_task(relay.send(p, None, CHAT, visiting=True)) for p in theirs]
        await asyncio.sleep(0.005)
        await asyncio.gather(*sends, other.send(ours))
        assert radio.sent == [theirs[0], ours, *theirs[1:]]
        assert b.used_by_class("relay")[URGENT] == 0
        big = raw(TEXT, bytes(150), [b"\x01"], DIRECT)
        while await relay.send(big, None, CHAT, visiting=True) is not None:
            pass
        used = b.used_s("relay")
        assert 0.9 * 36 < used <= 36  # Half of its 72 s.
        assert await relay.send(big) is not None
        await switch.stop()

    # A pretend radio: seconds of airtime go in no time at all.
    asyncio.run(body())


# Which packets are the other site's.


@needs_openssl
def test_ac10_only_what_came_over_is_the_other_sites(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        came, went = raw(TEXT, text(1), [A[:1]]), raw(TEXT, text(2), [A[:1]])
        pair.b._carried_here(came)
        assert pair.at_b.heard == [came]
        # As its repeater sends it: with itself added to the route.
        assert pair.b.visiting(raw(TEXT, text(1), [A[:1], B[:1]]))
        pair.a.carry(A, went)
        await settle()
        assert not pair.a.visiting(went)
        assert not pair.b.visiting(raw(TEXT, text(3), [A[:1], B[:1]]))
        assert not pair.b.visiting(b"")

    carrying(tmp_path, body)


# The repeater program counts what it hands over, so the minute is kept here instead.


def test_ac10_the_repeater_program_leaves_the_minute_to_banshee_v(tmp_path: Path) -> None:
    template, out, secrets = config(tmp_path)
    assert load(out)["duty_cycle"]["enforcement_enabled"] is False
    data = load(out)
    data["duty_cycle"] = {"enforcement_enabled": True, "max_airtime_per_minute": 3600}
    save(out, data)
    guest_config.prepare(template, out, VALUES, secrets, "repeater")
    assert load(out)["duty_cycle"] == {
        "enforcement_enabled": False,
        "max_airtime_per_minute": 3600,
    }


@pytest.mark.parametrize("section", ["", "duty_cycle:\n  max_airtime_per_minute: 3600\n"])
def test_ac10_so_does_one_from_an_older_template(tmp_path: Path, section: str) -> None:
    text_now = (DEPLOY / "repeater.example.yaml.template").read_text("utf-8")
    start = text_now.index("# banshee-v keeps the airtime limit")
    old = tmp_path / "old.yaml.template"
    old.write_text(text_now[:start] + section, "utf-8")
    out, secrets = tmp_path / "relay.yaml", tmp_path / "relay.passwords.json"
    room_passwords.save(secrets, "adm", "gst")
    guest_config.prepare(old, out, VALUES, secrets, "repeater")
    assert load(out)["duty_cycle"]["enforcement_enabled"] is False
    assert load(out)["metrics"]["network_usage"] is False


def test_ac10_a_room_server_keeps_its_own_minute(tmp_path: Path) -> None:
    template, out, secrets = config(tmp_path, "room_server")
    assert "duty_cycle" not in load(out)
    guest_config.prepare(template, out, VALUES, secrets, "room_server")
    assert "duty_cycle" not in load(out)


def test_ac10_every_repeater_is_built_and_run_with_the_minute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = with_template(tmp_path)
    add_repeater(path)
    roles: dict[str, Any] = dict(build_roles(load_settings(path)))
    made: list[float | None] = []

    class StopError(Exception): ...

    def modem_made(*_: Any, **given: Any) -> None:
        made.append(given["minute_s"])
        raise StopError

    monkeypatch.setattr(guest, "VirtualModem", modem_made)
    for role in roles.values():
        if isinstance(role, guest.GuestRole):
            role._prepare = None
            with pytest.raises(StopError):
                asyncio.run(role.run(Radio()))  # type: ignore[arg-type]
    assert made == [None, LOCAL_MINUTE_S]  # The room, then the repeater.
