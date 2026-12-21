"""Slice 3b-2: openHop's own network-modem client works unchanged against the virtual modem."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable, Coroutine
from typing import Any

from openhop_core.hardware.tcp_radio import TCPLoRaRadio

from banshee_v.airtime import LoraSettings
from banshee_v.budget import AirtimeBudget
from banshee_v.switch import RadioSwitch
from banshee_v.virtual_modem import ModemConfig, VirtualModem, crc16
from fake_radio import FakeRadio

LORA = LoraSettings(spreading_factor=8, bandwidth_hz=62_500, coding_rate=8, preamble_symbols=16)
CONFIG = ModemConfig(lora=LORA, frequency_hz=869_618_000, tx_power_dbm=10, sync_word=0x12)
TOKEN = "s3cret-token"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def client(port: int, token: str = TOKEN, frequency: int = 869_618_000) -> Any:
    return TCPLoRaRadio(
        host="127.0.0.1",
        port=port,
        token=token,
        frequency=frequency,
        bandwidth=62_500,
        spreading_factor=8,
        coding_rate=8,
        tx_power=22,
        sync_word=0x12,
        preamble_length=16,
        connect_timeout=2.0,
    )


async def wait_for(check: Callable[[], bool], timeout: float = 3.0) -> bool:
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if check():
            return True
        await asyncio.sleep(0.02)
    return check()


def run(test: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(test())


async def setup(
    tx_filter: Callable[[bytes], bool] | None = None,
    wanted: Callable[[bytes], bool] | None = None,
) -> tuple[FakeRadio, RadioSwitch, VirtualModem, int, list[bytes]]:
    radio = FakeRadio()
    budget = AirtimeBudget(
        total_fraction=0.10, window_s=3600.0, shares={"guest": 0.04, "other": 0.04}
    )
    switch = RadioSwitch(radio, budget, LORA)
    other: list[bytes] = []
    switch.attach("other").set_rx_callback(lambda d, r=None, s=None: other.append(d))
    port = free_port()
    modem = VirtualModem(
        switch.attach("guest"),
        CONFIG,
        token=TOKEN,
        port=port,
        tx_filter=tx_filter,
        wanted=wanted,
    )
    await switch.start()
    await modem.start()
    return radio, switch, modem, port, other


async def teardown(switch: RadioSwitch, modem: VirtualModem, guest: Any) -> None:
    await asyncio.to_thread(guest.cleanup)
    await modem.stop()
    await switch.stop()


def test_crc_is_ccitt_false() -> None:
    assert crc16(b"123456789") == 0x29B1


def test_the_real_client_connects_receives_and_sends() -> None:
    async def body() -> None:
        radio, switch, modem, port, other = await setup()
        guest = client(port)
        heard: list[bytes] = []
        guest.set_rx_callback(heard.append)
        assert await asyncio.to_thread(guest.begin)
        assert await wait_for(lambda: modem.ready)

        radio.hear(b"\x11over-the-air", rssi=-97, snr=-4.5)
        assert await wait_for(lambda: heard == [b"\x11over-the-air"])
        assert guest.get_last_rssi() == -97
        assert guest.get_last_snr() == -4.5

        meta = await guest.send(b"\x22from-guest")
        assert meta is not None
        assert meta["airtime_ms"] > 0
        assert radio.sent == [b"\x22from-guest"]
        assert other == [b"\x11over-the-air", b"\x22from-guest"]
        # The guest's reported power is the host's, whatever it asked for.
        assert guest.tx_power_actual == 10
        await teardown(switch, modem, guest)

    run(body)


def test_a_wrong_token_gets_nothing_and_sends_nothing() -> None:
    async def body() -> None:
        radio, switch, modem, port, _ = await setup()
        guest = client(port, token="wrong")
        heard: list[bytes] = []
        guest.set_rx_callback(heard.append)
        await asyncio.to_thread(guest.begin)
        await asyncio.sleep(0.3)
        assert not modem.ready
        radio.hear(b"\x11x")
        assert await guest.send(b"\x22x") is None
        await asyncio.sleep(0.2)
        assert heard == []
        assert radio.sent == []
        await teardown(switch, modem, guest)

    run(body)


def test_a_guest_cannot_retune_the_shared_radio() -> None:
    async def body() -> None:
        radio, switch, modem, port, _ = await setup()
        guest = client(port, frequency=868_000_000)
        await asyncio.to_thread(guest.begin)
        await asyncio.sleep(0.3)
        assert not modem.ready
        assert await guest.send(b"\x22x") is None
        assert radio.sent == []
        await teardown(switch, modem, guest)

    run(body)


def test_the_filter_refuses_what_the_guest_may_not_send() -> None:
    async def body() -> None:
        radio, switch, modem, port, _ = await setup(tx_filter=lambda p: p[0] != 0x99)
        guest = client(port)
        guest.set_rx_callback(lambda d: None)
        assert await asyncio.to_thread(guest.begin)
        assert await wait_for(lambda: modem.ready)
        assert await guest.send(b"\x99refused") is None
        assert await guest.send(b"\x22allowed") is not None
        assert radio.sent == [b"\x22allowed"]
        assert modem.refused == 1
        await teardown(switch, modem, guest)

    run(body)


def test_health_checks_are_answered() -> None:
    async def body() -> None:
        _, switch, modem, port, _ = await setup()
        guest = client(port)
        guest.set_rx_callback(lambda d: None)
        assert await asyncio.to_thread(guest.begin)
        assert await wait_for(lambda: modem.ready)
        status = await guest.get_modem_status()
        assert status is not None
        assert await guest.refresh_noise_floor() is not None
        await teardown(switch, modem, guest)

    run(body)


def test_the_modem_listens_on_localhost_only() -> None:
    async def body() -> None:
        _, switch, modem, _, _ = await setup()
        assert modem.address[0] == "127.0.0.1"
        await modem.stop()
        await switch.stop()

    run(body)


def test_a_connection_without_the_token_never_knocks_the_guest_off() -> None:
    """Console security AC1: only a connection that gives the token replaces the guest."""

    async def body() -> None:
        radio, switch, modem, port, _ = await setup()
        guest = client(port)
        heard: list[bytes] = []
        guest.set_rx_callback(heard.append)
        assert await asyncio.to_thread(guest.begin)
        assert await wait_for(lambda: modem.ready)
        # A stranger connects and says nothing, then one gives a wrong token.
        silent = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.sleep(0.1)
        intruder = client(port, token="wrong")
        await asyncio.to_thread(intruder.begin)
        await asyncio.sleep(0.2)
        assert modem.ready
        radio.hear(b"\x11still-here")
        assert await wait_for(lambda: heard == [b"\x11still-here"])
        assert await guest.send(b"\x22still-sending") is not None
        silent[1].close()
        await asyncio.to_thread(intruder.cleanup)
        # The guest itself reconnecting with the token still takes over.
        again = client(port)
        assert await asyncio.to_thread(again.begin)
        assert await wait_for(lambda: modem.ready)
        await asyncio.to_thread(guest.cleanup)
        await teardown(switch, modem, again)

    run(body)
