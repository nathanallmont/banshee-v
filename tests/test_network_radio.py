"""docs/requirements/many-radios.md, L1 to L9: a lost network radio is noticed."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from banshee_v.airtime import MAX_PAYLOAD_BYTES, time_on_air_s
from banshee_v.budget import AirtimeBudget
from banshee_v.network_radio import RETRY_S, SILENT_S, NetworkRadio
from banshee_v.service import build_radio, run_service
from banshee_v.settings import Settings, load_settings
from banshee_v.switch import RadioSwitch, radio_lost
from banshee_v.virtual_modem import VirtualModem
from fake_radio import FakeRadio
from test_service import ServiceRadio, settings_for
from test_virtual_modem import CONFIG, LORA, TOKEN, free_port, wait_for


class Board:
    """The far radio: notes what it was told to send, and when."""

    last_result = None
    packets_in = packets_out = 0

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.hears: Callable[..., None] | None = None

    def set_rx_callback(self, callback: Callable[..., None] | None) -> None:
        self.hears = callback

    async def send(self, packet: bytes, *_: Any, **__: Any) -> dict[str, float]:
        self.sent.append(packet)
        return {}

    def get_last_rssi(self) -> int:
        return -80

    def get_last_snr(self) -> float:
        return 8.0


class Line:
    """The internet between: up, cut (it closes) or silent (it swallows all, both ways)."""

    def __init__(self, port: int, to: int) -> None:
        self.port, self._to, self.state, self.tries = port, to, "up", 0
        self._writers: list[asyncio.StreamWriter] = []
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._joined, "127.0.0.1", self.port)

    async def _joined(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.tries += 1
        if self.state != "up":
            writer.close()
            return
        far_reader, far_writer = await asyncio.open_connection("127.0.0.1", self._to)
        self._writers += [writer, far_writer]
        await asyncio.gather(self._pipe(reader, far_writer), self._pipe(far_reader, writer))

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            while data := await reader.read(4096):
                if self.state != "silent":
                    writer.write(data)
        writer.close()

    def cut(self) -> None:
        self.state = "cut"
        for writer in self._writers:
            writer.close()
        self._writers.clear()

    def stop(self) -> None:
        self.cut()
        if self._server is not None:
            self._server.close()


class Far:
    def __init__(self, radio: Any, board: Board, line: Line) -> None:
        self.radio, self.board, self.line = radio, board, line

    async def until(self, connected: bool, timeout: float = 5.0) -> float:
        start = time.monotonic()
        assert await wait_for(lambda: self.radio.connected is connected, timeout)
        return time.monotonic() - start


def network_radio(port: int, **more: Any) -> Any:
    quick: dict[str, Any] = {
        "ask_every_s": 0.1,
        "silent_s": 0.4,
        "longest_packet_s": 0.2,
        "retry_s": (0.1, 0.2),
    }
    return NetworkRadio(
        host="127.0.0.1",
        port=port,
        token=TOKEN,
        frequency=869_618_000,
        bandwidth=62_500,
        spreading_factor=8,
        coding_rate=8,
        sync_word=0x12,
        preamble_length=16,
        lbt_enabled=False,
        connect_timeout=1.0,
        **{**quick, **more},
    )


@contextlib.asynccontextmanager
async def far(state: str = "up", **more: Any) -> AsyncIterator[Far]:
    board = Board()
    modem = VirtualModem(board, CONFIG, token=TOKEN, port=free_port())  # type: ignore[arg-type]
    await modem.start()
    line = Line(free_port(), modem.address[1])
    line.state = state
    await line.start()
    radio = network_radio(line.port, **more)
    radio.set_rx_callback(lambda _packet: None)
    try:
        assert await asyncio.to_thread(radio.begin)
        yield Far(radio, board, line)
    finally:
        await asyncio.to_thread(radio.cleanup)
        line.stop()
        await modem.stop()


def with_far(body: Callable[[Far], Awaitable[None]], state: str = "up", **more: Any) -> None:
    async def whole() -> None:
        async with far(state, **more) as it:
            await body(it)

    asyncio.run(whole())


def test_l1_a_cut_line_is_noticed_and_comes_back() -> None:
    async def body(it: Far) -> None:
        assert it.radio.connected and it.radio.check_radio_health()
        assert await it.radio.send(b"one") is not None
        it.line.cut()
        assert await it.until(False) < 1
        assert not it.radio.check_radio_health()
        it.line.state = "up"
        await it.until(True)
        assert it.radio.check_radio_health()
        assert await it.radio.send(b"two") is not None
        assert it.board.sent == [b"one", b"two"]

    with_far(body)


def test_l1_a_silent_line_is_noticed_after_its_time_and_comes_back() -> None:
    async def body(it: Far) -> None:
        it.line.state = "silent"
        assert 0.4 < await it.until(False) < 2
        it.line.state = "up"
        await it.until(True)
        assert await it.radio.send(b"two") is not None

    with_far(body)


def test_l1_a_quiet_channel_is_not_a_lost_line() -> None:
    async def body(it: Far) -> None:
        for _ in range(30):
            await asyncio.sleep(0.05)
            assert it.radio.connected
        assert it.line.tries == 1

    with_far(body)


def test_l1_the_longest_packet_is_allowed_for(tmp_path: Path) -> None:
    async def body(it: Far) -> None:
        it.line.state = "silent"
        await asyncio.sleep(1.0)
        assert it.radio.connected
        await it.until(False)

    with_far(body, longest_packet_s=1.2)
    radio: Any = build_radio(network_settings(tmp_path))
    longest = time_on_air_s(load_settings(tmp_path / "s.toml").lora, MAX_PAYLOAD_BYTES)
    assert isinstance(radio, NetworkRadio)
    assert radio._lost_after_s == SILENT_S + longest


def test_l3_a_lost_radio_refuses_at_once_and_charges_nothing() -> None:
    async def body(it: Far) -> None:
        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"x": 0.1})
        switch = RadioSwitch(it.radio, budget, LORA)
        port = switch.attach("x")
        await switch.start()
        try:
            it.line.cut()
            await it.until(False)
            start = time.monotonic()
            for n in range(20):
                assert await port.send(bytes([0x11, 0, n])) is None
            assert port.last_result is not None and port.last_result.reason == "failed"
            assert await it.radio.send(b"past the switch") is None
            assert time.monotonic() - start < 0.5
            assert budget.used_s() == 0
            it.line.state = "up"
            await it.until(True)
            await asyncio.sleep(0.3)
            assert it.board.sent == []
        finally:
            await switch.stop()

    with_far(body)


def test_l3_what_is_queued_when_it_is_lost_is_let_go() -> None:
    class Lossy(FakeRadio):
        connected = True

        async def send(self, data: bytes) -> dict[str, object] | None:
            self.connected = False
            return await super().send(data)

    async def body() -> None:
        radio = Lossy(send_s=0.05)
        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"x": 0.1})
        switch = RadioSwitch(radio, budget, LORA)
        switch.attach("x")
        await switch.start()
        results = await asyncio.gather(
            *(switch.transmit("x", bytes([0x11, 0, n])) for n in range(3))
        )
        await switch.stop()
        assert [r.reason for r in results] == ["sent", "failed", "failed"]
        assert len(radio.sent) == 1

    asyncio.run(body())


def test_l4_nothing_sent_into_a_lost_line_goes_out_when_it_is_back() -> None:
    async def body(it: Far) -> None:
        it.line.state = "silent"
        sending = asyncio.create_task(it.radio.send(b"into the void"))
        await it.until(False)
        assert await asyncio.wait_for(sending, 1.0) is None  # Not openHop's 10 seconds.
        it.line.state = "up"
        await it.until(True)
        await asyncio.sleep(0.3)
        assert it.board.sent == []

    with_far(body)


def test_l4_a_command_does_not_wait_for_a_lost_line() -> None:
    async def body(it: Far) -> None:
        it.line.cut()
        await it.until(False)
        waiting = asyncio.create_task(it.radio._send_command(1, b"held", expect_cmd=2, timeout=5))
        await asyncio.sleep(0)
        it.line.state = "up"
        await it.until(True)
        assert await waiting is None
        await asyncio.sleep(0.2)
        assert it.board.sent == []

    with_far(body)


def test_l4_a_lost_line_is_closed_with_what_is_unsent_dropped() -> None:
    import socket as sockets

    async def body(it: Far) -> None:
        sock = it.radio._sock
        lingers: list[bytes] = []
        ended = it.radio._sock.shutdown

        class Seen:
            def __getattr__(self, name: str) -> Any:
                return getattr(sock, name)

            def shutdown(self, how: int) -> None:
                lingers.append(sock.getsockopt(sockets.SOL_SOCKET, sockets.SO_LINGER, 8))
                ended(how)

        it.radio._sock = Seen()
        it.line.state = "silent"
        await it.until(False)
        assert lingers and lingers[0][0] == 1 and not any(lingers[0][1:])

    with_far(body)


def test_l5_it_is_tried_again_for_as_long_as_it_takes() -> None:
    assert RETRY_S == (1.0, 2.0, 5.0)

    async def body(it: Far) -> None:
        it.line.cut()
        spent = time.process_time()
        assert await wait_for(lambda: it.line.tries >= 8)
        assert time.process_time() - spent < 1  # A closed line is not asked over and over.
        it.line.state = "up"
        assert await it.until(True) < 1

    with_far(body, retry_s=(0.05, 0.1))


def test_l8_the_log_has_one_line_for_the_loss_and_one_for_the_return(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def body(it: Far) -> None:
        it.line.cut()
        assert await wait_for(lambda: it.line.tries >= 6)
        it.line.state = "up"
        await it.until(True)

    with caplog.at_level(logging.INFO):
        with_far(body)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert text.count("the network radio is not connected") == 1
    assert text.count("could not be reached") == 1
    assert text.count("connected again") == 1
    assert text.count("Reconnect attempt") == text.count("TCP re-connected") == 0
    assert TOKEN not in text


# The service.


def network_settings(tmp_path: Path, more: str = "") -> Settings:
    settings_for(tmp_path, "30")
    path = tmp_path / "s.toml"
    text = path.read_text(encoding="utf-8")
    start = text.index("[modem]")
    end = text.index("[", start + 1)
    modem = '[modem]\nkind = "tcp"\nhost = "192.0.2.9"\nport = 5055\ntoken_file = "t"\n'
    path.write_text(text[:start] + modem + more + "\n" + text[end:], encoding="utf-8")
    (tmp_path / "t").write_text(TOKEN, encoding="utf-8")
    return load_settings(path)


class Remote(ServiceRadio):
    """A network radio as the service sees it, that can be lost."""

    def __init__(self, connected: bool = True) -> None:
        super().__init__()
        self.connected = connected
        self.gain: list[bool] = []

    def check_radio_health(self) -> bool:
        return self.connected and self.healthy

    def supports_fem_rx_gain(self) -> bool:
        return self.connected

    def set_fem_rx_gain(self, enabled: bool) -> None:
        self.gain.append(enabled)

    def get_fem_state(self) -> dict[str, bool]:
        return {"rx_gain": self.gain[-1]}


def own_ports(tmp_path: Path) -> Settings:
    """Ports nothing else uses, so tests can run side by side."""
    path = tmp_path / "s.toml"
    text = re.sub(
        r"(?m)^port = 50\d\d$", lambda _: f"port = {free_port()}", path.read_text("utf-8")
    )
    path.write_text(text, encoding="utf-8")
    return load_settings(path)


def serve(
    settings: Settings, radio: Remote, body: Callable[[Path, list[str]], Awaitable[None]]
) -> None:
    async def whole() -> None:
        notes: list[str] = []
        stop = asyncio.Event()
        task = asyncio.create_task(
            run_service(settings, radio_factory=lambda _: radio, stop=stop, notify=notes.append)
        )
        await wait_for(lambda: "READY=1" in notes or task.done())
        try:
            await body(settings.health_file, notes)
        finally:
            stop.set()
            await task

    asyncio.run(whole())


def says(path: Path, modem: str) -> Callable[[], bool]:
    return lambda: path.exists() and f'"modem": "{modem}"' in path.read_text(encoding="utf-8")


def test_l2_l6_the_loss_shows_soon_and_the_service_goes_on(tmp_path: Path) -> None:
    radio = Remote()

    async def body(health: Path, notes: list[str]) -> None:
        assert await wait_for(says(health, "ok"))
        fed = notes.count("WATCHDOG=1")
        radio.connected = False
        assert await wait_for(says(health, "not connected"), 2.0)
        assert notes.count("WATCHDOG=1") > fed
        radio.connected = True
        assert await wait_for(says(health, "ok"), 2.0)
        assert '"state": "running"' in health.read_text(encoding="utf-8")

    settings_for(tmp_path, "30")
    serve(own_ports(tmp_path), radio, body)


def test_l6_a_fault_that_is_not_a_lost_line_still_stops_the_watchdog(tmp_path: Path) -> None:
    radio = Remote()
    radio.healthy = False

    async def body(health: Path, notes: list[str]) -> None:
        assert await wait_for(says(health, "not answering"))
        assert "WATCHDOG=1" not in notes

    settings_for(tmp_path, "0.05")
    serve(own_ports(tmp_path), radio, body)


def test_l9_the_amplifier_is_set_when_a_radio_away_at_the_start_connects(tmp_path: Path) -> None:
    path = tmp_path / "s.toml"
    settings_for(tmp_path, "30")
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("[radio]", "[radio]\nreceive_amplifier = false"), "utf-8")
    radio = Remote(connected=False)

    async def body(health: Path, notes: list[str]) -> None:
        assert await wait_for(says(health, "not connected"))
        assert radio.gain == []
        radio.connected = True
        assert await wait_for(lambda: radio.gain == [False], 2.0)
        await asyncio.sleep(0.2)
        assert radio.gain == [False]

    serve(own_ports(tmp_path), radio, body)


def test_a_radio_without_a_line_is_never_lost() -> None:
    assert not radio_lost(FakeRadio())
