"""A stand-in guest: openHop's network-modem client sends one packet, then waits (or exits)."""

import asyncio
import sys

from openhop_core.hardware.tcp_radio import TCPLoRaRadio


async def main(port: int, token: str, packet_hex: str, then: str) -> None:
    radio = TCPLoRaRadio(
        host="127.0.0.1",
        port=port,
        token=token,
        frequency=869_618_000,
        bandwidth=62_500,
        spreading_factor=8,
        coding_rate=8,
        tx_power=10,
        sync_word=0x12,
        preamble_length=16,
    )
    radio.set_rx_callback(lambda data: None)
    radio.begin()
    await radio.send(bytes.fromhex(packet_hex))
    if then == "exit":
        sys.exit(3)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]))
