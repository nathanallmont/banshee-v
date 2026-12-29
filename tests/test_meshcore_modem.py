"""docs/requirements/meshcore-modem.md: a radio running MeshCore's own modem software."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import struct
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import serial  # type: ignore[import-untyped]

from banshee_v.airtime import (
    MAX_PAYLOAD_BYTES,
    LoraSettings,
    meshcore_preamble,
    time_on_air_s,
)
from banshee_v.budget import AirtimeBudget
from banshee_v.classes import BULK, CHAT
from banshee_v.listen import ListenRules
from banshee_v.meshcore_modem import MeshCoreModem
from banshee_v.service import build_radio, run_service, set_receive_amplifier
from banshee_v.settings import Settings, load_settings
from banshee_v.switch import RadioSwitch, radio_lost
from banshee_v.virtual_modem import ModemConfig
from banshee_v.web.console import Console
from banshee_v.web.manage_pages import radio_editor
from test_network_radio import own_ports, says
from test_service import settings_for
from test_virtual_modem import wait_for

END, ESCAPE = 0xC0, 0xDB
SET_RADIO, SET_POWER, GET_RADIO, GET_POWER, BUSY, AIRTIME = 0x09, 0x0A, 0x0B, 0x0C, 0x0E, 0x0F
VERSION, PING, CAPABILITIES, SET_AMPLIFIER, GET_AMPLIFIER = 0x11, 0x17, 0x1B, 0x1E, 0x1F
OK, ERROR, SENT, READINGS = 0xF0, 0xF1, 0xF8, 0xF9
FREQUENCY = 869_618_000


def escaped(body: bytes) -> bytes:
    inside = body.replace(b"\xdb", b"\xdb\xdd").replace(b"\xc0", b"\xdb\xdc")
    return bytes([END]) + inside + bytes([END])


class Board:
    """MeshCore 1.19.0's kiss_modem on a board, as its source answers."""

    def __init__(self) -> None:
        self.plugged = True
        self.modem_software = True
        self.needs_ready = False  # Answers only once DTR is raised, as nRF52 boards do.
        self.on_air: list[bytes] = []
        self.busy = self.mute_busy = False
        self.busy_asked = 0
        self.radio, self.power = b"", 0
        self.keeps_other: bytes | None = None
        self.chip: bytes | None = None  # What the radio stays on, whatever the modem says back.
        self.loses: dict[int, int] = {}  # Answers dropped, as when its output queue is full.
        self.sending = False
        self.keeps_power: int | None = None
        self.extra_preamble = 0
        self.confirms = 0x01
        self.send_s = 0.0
        self.amplifier: int | None = None  # None: the board has no such control.
        self.keeps_amplifier: int | None = None
        self.opened = 0
        self.lines: list[Line] = []

    def lora(self) -> LoraSettings:
        _, bandwidth, sf, cr = struct.unpack("<IIBB", self.chip or self.radio)
        return LoraSettings(sf, bandwidth, cr, (32 if sf <= 8 else 16) + self.extra_preamble)

    def answer(self, line: Line, frame: bytes) -> None:
        if not self.modem_software or (self.needs_ready and not line.dtr):
            return
        if frame[0] == 0x00:
            self._send(line, frame[1:])
        elif frame[0] == 0x06:
            reply = self._hardware(frame[1], frame[2:])
            if self.loses.get(frame[1], 0) > 0:
                self.loses[frame[1]] -= 1
            elif reply is not None:
                line.give(escaped(b"\x06" + reply))

    def _send(self, line: Line, packet: bytes) -> None:
        if self.sending:  # It holds one at a time.
            line.give(escaped(bytes([0x06, ERROR, 0x07])))
            return
        self.sending = True

        def done() -> None:
            self.on_air.append(packet)
            self.sending = False
            self.lines[-1].give(escaped(bytes([0x06, SENT, self.confirms])))

        threading.Timer(self.send_s, done).start()

    def _hardware(self, asked: int, data: bytes) -> bytes | None:
        said = bytes([asked | 0x80])
        if asked == PING:
            return said
        if asked == VERSION:
            return said + b"\x02\x00"
        if asked == SET_RADIO:
            self.radio = self.keeps_other or data
            return bytes([OK])
        if asked == SET_POWER:
            self.power = data[0] if self.keeps_power is None else self.keeps_power
            return bytes([OK])
        if asked == GET_RADIO:
            return said + self.radio
        if asked == GET_POWER:
            return said + bytes([self.power])
        if asked == AIRTIME:
            return said + struct.pack("<I", int(time_on_air_s(self.lora(), data[0]) * 1000))
        if asked == BUSY:
            self.busy_asked += 1
            return None if self.mute_busy else said + bytes([self.busy])
        if asked == CAPABILITIES:
            return said + struct.pack("<I", 0 if self.amplifier is None else 0x02)
        if asked in (SET_AMPLIFIER, GET_AMPLIFIER) and self.amplifier is not None:
            if asked == SET_AMPLIFIER:
                kept = self.keeps_amplifier
                self.amplifier = data[1] & 1 if kept is None else kept
            return bytes([GET_AMPLIFIER | 0x80, 0x01, self.amplifier])
        return bytes([ERROR, 0x05])

    def hears(self, packet: bytes, rssi: int, snr: float) -> None:
        readings = struct.pack("<bb", int(snr * 4), rssi)
        self.lines[-1].give(escaped(b"\x00" + packet) + escaped(bytes([0x06, READINGS]) + readings))

    def unplug(self) -> None:
        self.plugged = False
        if self.amplifier is not None:
            self.amplifier = 0

    def open(self, **asked: Any) -> Line:
        if not self.plugged:
            raise serial.SerialException(2, "could not open port")
        self.opened += 1
        self.lines.append(Line(self))
        return self.lines[-1]


class Line:
    """The USB port, as pyserial has it."""

    def __init__(self, board: Board) -> None:
        self._board, self._out, self._in = board, bytearray(), bytearray()
        self._more = threading.Condition()
        self.is_open, self.dtr, self.write_timeout = True, False, 1.0

    def give(self, data: bytes) -> None:
        with self._more:
            self._out += data
            self._more.notify_all()

    def _check(self) -> None:
        if not self._board.plugged or not self.is_open:
            raise serial.SerialException("device disconnected")

    @property
    def in_waiting(self) -> int:
        self._check()
        return len(self._out)

    def read(self, count: int) -> bytes:
        with self._more:
            if not self._out:
                self._more.wait(0.05)
            self._check()
            taken = bytes(self._out[:count])
            del self._out[:count]
            return taken

    def write(self, data: bytes) -> int:
        self._check()
        self._in += data
        *whole, rest = bytes(self._in).split(bytes([END]))
        self._in = bytearray(rest)
        for frame in whole:
            if frame:
                plain = frame.replace(b"\xdb\xdc", b"\xc0").replace(b"\xdb\xdd", b"\xdb")
                self._board.answer(self, plain)
        return len(data)

    def reset_input_buffer(self) -> None:
        self._out.clear()

    def reset_output_buffer(self) -> None: ...

    def cancel_read(self) -> None: ...

    def cancel_write(self) -> None: ...

    def close(self) -> None:
        self.is_open = False


LORA = LoraSettings(8, 62_500, 8, 16, sent_preamble=32)


@pytest.fixture
def board(monkeypatch: pytest.MonkeyPatch) -> Board:
    it = Board()
    monkeypatch.setattr(serial, "Serial", it.open)
    monkeypatch.setattr("banshee_v.meshcore_modem.ANSWER_S", 0.3)
    return it


def modem(**more: Any) -> MeshCoreModem:
    asked: dict[str, Any] = {"lora": LORA, "frequency_hz": FREQUENCY, "tx_power_dbm": 10}
    quick = {"settle_s": 0.0, "retry_s": 0.1, "tries": 1}
    return MeshCoreModem("COM9", **{**asked, **quick, **more})


@contextlib.asynccontextmanager
async def running(**more: Any) -> AsyncIterator[MeshCoreModem]:
    radio = modem(**more)
    try:
        assert await asyncio.to_thread(radio.begin)
        yield radio
    finally:
        await asyncio.to_thread(radio.cleanup)


def with_modem(body: Callable[[MeshCoreModem], Awaitable[None]], **more: Any) -> None:
    async def whole() -> None:
        async with running(**more) as radio:
            await body(radio)

    asyncio.run(whole())


def refused(**more: Any) -> str:
    radio = modem(**more)
    try:
        with pytest.raises(RuntimeError) as why:
            radio.begin()
    finally:
        radio.cleanup()
    return str(why.value)


# AC1: the settings.


def meshcore_settings(tmp_path: Path, radio: str = "", more: str = "") -> Settings:
    settings_for(tmp_path, "30")
    path = tmp_path / "s.toml"
    text = path.read_text(encoding="utf-8")
    start = text.index("[modem]")
    end = text.index("[", start + 1)
    table = f'[modem]\nkind = "meshcore"\ndevice = "/dev/ttyACM1"\n{more}\n'
    text = text[:start] + table + text[end:]
    if radio:
        key = radio.split(" =")[0]
        old = next(line for line in text.splitlines() if line.startswith(key + " "))
        text = text.replace(old, radio)
    path.write_text(text, encoding="utf-8")
    return load_settings(path)


def test_ac1_the_settings_choose_it(tmp_path: Path) -> None:
    settings = meshcore_settings(tmp_path)
    assert (settings.modem.kind, settings.modem.device) == ("meshcore", "/dev/ttyACM1")
    radio: Any = build_radio(settings)
    assert isinstance(radio, MeshCoreModem)
    assert (radio.port, radio.frequency, radio.tx_power) == (
        "/dev/ttyACM1",
        settings.frequency_hz,
        settings.tx_power_dbm,
    )
    with pytest.raises(ValueError, match="host"):
        meshcore_settings(tmp_path, more='host = "192.0.2.1"')


def test_ac1_the_other_kinds_are_as_they_were(tmp_path: Path) -> None:
    settings = settings_for(tmp_path)
    assert settings.modem.kind == "usb"
    assert settings.lora.sent_preamble is None


def test_ac1_a_power_below_0_is_refused_in_the_settings(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="tx_power_dbm"):
        meshcore_settings(tmp_path, radio="tx_power_dbm = -3")


# AC2: the settings reach the radio, or it does not start.


def test_ac2_the_radio_gets_the_settings(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        assert struct.unpack("<IIBB", board.radio) == (FREQUENCY, 62_500, 8, 8)
        assert board.power == 10
        assert radio.connected and radio.check_radio_health()

    with_modem(body)


@pytest.mark.parametrize(
    ("kept", "named"),
    [
        ((FREQUENCY + 1000, 62_500, 8, 8), "frequency"),
        ((FREQUENCY, 125_000, 8, 8), "bandwidth"),
        ((FREQUENCY, 62_500, 9, 8), "spreading factor"),
        ((FREQUENCY, 62_500, 8, 5), "coding rate"),
    ],
)
def test_ac2_a_setting_that_did_not_take_is_named(
    board: Board, kept: tuple[int, int, int, int], named: str
) -> None:
    board.keeps_other = struct.pack("<IIBB", *kept)
    assert named in refused()


def test_ac2_a_power_that_did_not_take_is_named(board: Board) -> None:
    board.keeps_power = 22
    assert "power" in refused()


def test_ac2_a_radio_that_stayed_on_its_old_settings_is_refused(board: Board) -> None:
    """The modem says back what it was sent; only its airtime shows what the radio is on."""
    board.chip = struct.pack("<IIBB", FREQUENCY, 250_000, 8, 8)
    assert "did not take its settings" in refused()


def test_ac2_a_lost_answer_is_asked_for_again(board: Board) -> None:
    board.loses = {GET_RADIO: 1, GET_POWER: 1, AIRTIME: 1, CAPABILITIES: 1}

    async def body(radio: MeshCoreModem) -> None:
        assert radio.connected and board.opened == 1

    with_modem(body)


def test_ac2_no_answer_is_not_called_a_refusal(
    board: Board, caplog: pytest.LogCaptureFixture
) -> None:
    board.loses = {GET_POWER: 1000}

    async def body(radio: MeshCoreModem) -> None:
        assert radio_lost(radio)
        assert "did not say what its settings are" in caplog.text
        board.loses = {}
        assert await wait_for(lambda: radio.connected, 10)

    with_modem(body)


def test_ac2_it_is_checked_again_after_a_break(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        board.unplug()
        assert await wait_for(lambda: not radio.connected, 3)
        board.keeps_power = 22
        board.plugged = True
        await asyncio.sleep(1.0)
        assert not radio.connected
        board.keeps_power = None
        assert await wait_for(lambda: radio.connected, 5)

    with_modem(body)


# AC3: it listens first.


def switched(radio: Any, rules: ListenRules) -> RadioSwitch:
    budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"x": 0.1})
    return RadioSwitch(radio, budget, LORA, listen=rules)


def test_ac3_chat_waits_for_a_quiet_channel_and_bulk_gives_way(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        switch = switched(radio, ListenRules(max_wait_s=0.6, retry_s=0.05))
        switch.attach("x")
        await switch.start()
        try:
            board.busy = True
            chat = asyncio.create_task(switch.transmit("x", b"\x11\x00chat", klass=CHAT))
            await asyncio.sleep(0.3)
            assert board.busy_asked > 1 and board.on_air == []
            board.busy = False
            assert (await chat).reason == "sent"
            board.busy = True
            bulk = asyncio.create_task(switch.transmit("x", b"\x11\x00bulk", klass=BULK))
            await asyncio.sleep(1.0)
            assert board.on_air == [b"\x11\x00chat"]
            board.busy = False
            assert await wait_for(lambda: b"\x11\x00bulk" in board.on_air, 5)
            await bulk
        finally:
            await switch.stop()

    with_modem(body)


def test_ac3_no_answer_is_told_from_a_quiet_channel(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        board.busy = True
        assert await radio.perform_cad(timeout=1.0) is True
        board.busy = False
        assert await radio.perform_cad(timeout=1.0) is False
        board.mute_busy = True
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            await radio.perform_cad(timeout=0.3)
        assert time.monotonic() - start < 1

    with_modem(body)


def test_ac3_a_late_answer_is_not_taken_for_the_next(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        board.mute_busy = True
        with pytest.raises(TimeoutError):
            await radio.perform_cad(timeout=0.2)
        board.lines[-1].give(escaped(bytes([0x06, BUSY | 0x80, 1])))
        await asyncio.sleep(0.2)
        board.mute_busy = False
        assert await radio.perform_cad(timeout=1.0) is False

    with_modem(body)


# AC4: the time on the air.


def test_ac4_the_opening_signal_is_the_modems_own() -> None:
    assert [meshcore_preamble(sf) for sf in (7, 8, 9, 12)] == [32, 32, 16, 16]
    # What the Wio Tracker L1 reported for its advert, 2026-12-28.
    assert time_on_air_s(LORA, 119) == pytest.approx(1.196, rel=0.01)


def test_ac4_the_settings_count_it(tmp_path: Path) -> None:
    lora = meshcore_settings(tmp_path).lora
    assert lora.sent_preamble == meshcore_preamble(lora.spreading_factor)
    plain = dataclasses.replace(lora, sent_preamble=None)
    extra = (lora.sent_preamble or 0) - lora.preamble_symbols
    assert time_on_air_s(lora, 50) - time_on_air_s(plain, 50) == pytest.approx(
        extra * lora.symbol_s
    )


def test_ac4_repeaters_and_rooms_may_ask_as_before(tmp_path: Path) -> None:
    settings = meshcore_settings(tmp_path)
    plain = dataclasses.replace(settings.lora, sent_preamble=None)
    config = ModemConfig(settings.lora, FREQUENCY, 10, 0x12)
    assert config.matches(ModemConfig(plain, FREQUENCY, 10, 0x12).packed())


def test_ac4_a_modem_that_sends_for_longer_is_refused(board: Board) -> None:
    board.extra_preamble = 32
    assert "longer" in refused()


# AC5: sent means sent.


def test_ac5_only_a_confirmed_send_counts(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        assert await radio.send(b"\x11\x00one") is not None
        board.confirms = 0x00
        assert await radio.send(b"\x11\x00two") is None

    with_modem(body)


def test_ac5_the_longest_packet_at_the_slowest_setting_is_waited_for(board: Board) -> None:
    slow = LoraSettings(12, 62_500, 8, 16, sent_preamble=16)
    longest = time_on_air_s(slow, MAX_PAYLOAD_BYTES)
    radio = modem(lora=slow)
    # The modem itself waits up to 1.5 packets for a quiet channel, and gives a send 1.5 its time.
    assert radio.wait_s(MAX_PAYLOAD_BYTES) > 3 * longest
    assert modem().wait_s(20) < 6

    async def body(it: MeshCoreModem) -> None:
        waits: list[float] = []
        real = it.send_frame_and_wait

        def noted(data: bytes, timeout: float = 0, **kw: Any) -> bool:
            waits.append(timeout)
            return bool(real(data, timeout, **kw))

        it.send_frame_and_wait = noted
        assert await it.send(bytes([0x11]) * MAX_PAYLOAD_BYTES) is not None
        assert waits == [it.wait_s(MAX_PAYLOAD_BYTES)]

    with_modem(body)


def test_ac5_the_end_of_an_earlier_packet_is_not_taken_for_this_one(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        board.send_s = 0.5
        board.answer(board.lines[-1], b"\x00\x11\x00before")  # Left from before a restart.
        assert await radio.send(b"\x11\x00new") is not None
        assert board.on_air == [b"\x11\x00before", b"\x11\x00new"]
        assert await radio.send(b"\x11\x00next") is not None
        assert board.on_air[2:] == [b"\x11\x00next"]

    with_modem(body)


# AC6: unplugged and back.


@pytest.mark.parametrize("needs_ready", [False, True])
def test_ac6_a_radio_away_at_the_start_is_lost_until_it_comes(
    board: Board, needs_ready: bool
) -> None:
    board.plugged, board.needs_ready = False, needs_ready

    async def body(radio: MeshCoreModem) -> None:
        assert radio_lost(radio) and not radio.check_radio_health()
        board.plugged = True
        assert await wait_for(lambda: radio.connected, 15)
        assert await radio.send(b"\x11\x00new") is not None

    with_modem(body)


def test_ac6_one_lost_ping_is_not_a_lost_radio(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        board.loses = {PING: 1}
        assert await asyncio.to_thread(radio.check_radio_health)
        assert radio.connected and board.opened == 1
        board.loses = {PING: 3}
        assert not await asyncio.to_thread(radio.check_radio_health)
        assert await wait_for(lambda: board.opened > 1, 3)

    with_modem(body)


def test_ac6_unplugged_is_lost_and_it_comes_back_by_itself(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        board.unplug()
        start = time.monotonic()
        assert await wait_for(lambda: radio_lost(radio), 3)
        assert time.monotonic() - start < 2
        assert not radio.check_radio_health()
        assert await radio.send(b"\x11\x00lost") is None
        board.plugged = True
        assert await wait_for(lambda: not radio_lost(radio), 5)
        await asyncio.sleep(0.3)
        assert board.on_air == []
        assert await radio.send(b"\x11\x00new") is not None
        assert board.on_air == [b"\x11\x00new"]

    with_modem(body)


def test_ac6_a_packet_left_from_before_is_let_go(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        board.unplug()
        assert await wait_for(lambda: radio_lost(radio), 3)
        radio.tx_buffer.append(escaped(b"\x00\x11\x00old"))
        board.plugged = True
        assert await wait_for(lambda: not radio_lost(radio), 5)
        await asyncio.sleep(0.3)
        assert board.on_air == []

    with_modem(body)


def test_ac6_the_service_goes_on_and_says_so(board: Board, tmp_path: Path) -> None:
    meshcore_settings(tmp_path)
    settings = own_ports(tmp_path)

    async def body() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            run_service(
                settings,
                radio_factory=lambda s: modem(
                    lora=s.lora, frequency_hz=s.frequency_hz, tx_power_dbm=s.tx_power_dbm
                ),
                stop=stop,
                notify=lambda _: None,
            )
        )
        try:
            assert await wait_for(says(settings.health_file, "ok"), 10)
            board.unplug()
            assert await wait_for(says(settings.health_file, "not connected"), 5)
            board.plugged = True
            assert await wait_for(says(settings.health_file, "ok"), 10)
            assert not task.done()
        finally:
            stop.set()
            await task

    asyncio.run(body())


# AC7: only on a radio running the modem software.


def test_ac7_other_software_is_refused_plainly(board: Board) -> None:
    board.modem_software = False
    why = refused()
    assert "COM9" in why and "MeshCore's modem software" in why


def test_ac7_no_radio_there_is_said_as_such(board: Board, caplog: pytest.LogCaptureFixture) -> None:
    board.plugged = False

    async def body(radio: MeshCoreModem) -> None:
        assert radio_lost(radio)
        assert "COM9" in caplog.text and "open" in caplog.text
        assert "MeshCore's modem software" not in caplog.text

    with_modem(body)


def test_ac7_a_board_that_needs_the_ready_signal_gets_it(board: Board) -> None:
    board.needs_ready = True

    async def body(radio: MeshCoreModem) -> None:
        assert radio.connected
        board.unplug()
        assert await wait_for(lambda: not radio.connected, 3)
        board.plugged = True
        assert await wait_for(lambda: radio.connected, 5)

    with_modem(body)


def test_ac7_a_board_that_answers_is_not_restarted(board: Board) -> None:
    async def body(_radio: MeshCoreModem) -> None:
        assert board.opened == 1 and board.lines[0].dtr is False

    with_modem(body)


# AC8: what the board cannot do.


def test_ac8_an_amplifier_it_does_not_have_is_refused(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        await set_receive_amplifier(radio, None)
        with pytest.raises(RuntimeError, match="no receive amplifier"):
            await set_receive_amplifier(radio, False)

    with_modem(body)


def test_ac8_one_it_has_is_set_and_set_again_after_a_break(board: Board) -> None:
    board.amplifier = 0

    async def body(radio: MeshCoreModem) -> None:
        await set_receive_amplifier(radio, True)
        assert board.amplifier == 1
        board.unplug()
        assert await wait_for(lambda: not radio.connected, 3)
        board.plugged = True
        assert await wait_for(lambda: radio.connected, 5)
        assert board.amplifier == 1

    with_modem(body)


def test_ac8_the_service_runs_on_and_shows_that_there_is_none(
    board: Board, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    meshcore_settings(tmp_path)
    path = tmp_path / "s.toml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("[radio]", "[radio]\nreceive_amplifier = false"), "utf-8")
    settings = own_ports(tmp_path)
    consoles: list[Console] = []

    class Seen(Console):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            consoles.append(self)

    monkeypatch.setattr("banshee_v.service.Console", Seen)

    async def body() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            run_service(
                settings,
                radio_factory=lambda s: modem(
                    lora=s.lora, frequency_hz=s.frequency_hz, tx_power_dbm=s.tx_power_dbm
                ),
                stop=stop,
                notify=lambda _: None,
            )
        )
        try:
            assert await wait_for(says(settings.health_file, "ok"), 10)
            assert not task.done()
            snapshot = consoles[0].snapshot()
            assert snapshot["no_amplifier"] is True
            assert "(not fitted)" in radio_editor(snapshot, "t", "v")
            assert "(not fitted)" not in radio_editor({**snapshot, "no_amplifier": False}, "t", "v")
        finally:
            stop.set()
            await task

    asyncio.run(body())


def test_ac8_a_lost_answer_does_not_leave_the_amplifier_wrong(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openhop_core.hardware.kiss_modem_wrapper.RESPONSE_TIMEOUT", 0.5)
    board.amplifier = 0

    async def body(radio: MeshCoreModem) -> None:
        board.loses = {SET_AMPLIFIER: 1}
        await set_receive_amplifier(radio, True)
        board.unplug()
        assert await wait_for(lambda: not radio.connected, 3)
        board.keeps_amplifier = 0
        board.plugged = True
        await asyncio.sleep(1.0)
        assert not radio.connected
        board.keeps_amplifier = None
        assert await wait_for(lambda: radio.connected, 10)
        assert board.amplifier == 1

    with_modem(body)


# Hearing.


def test_each_packet_is_heard_with_its_own_readings(board: Board) -> None:
    async def body(radio: MeshCoreModem) -> None:
        heard: list[tuple[bytes, Any, Any]] = []
        radio.set_rx_callback(
            lambda data: heard.append((data, radio.get_last_rssi(), radio.get_last_snr()))
        )
        board.hears(b"\x15\xc0\xdbone", -80, 7.5)
        board.hears(b"\x15\x00two", -101, -4.25)
        assert await wait_for(lambda: len(heard) == 2, 3)
        assert heard == [(b"\x15\xc0\xdbone", -80, 7.5), (b"\x15\x00two", -101, -4.25)]
        radio.set_rx_callback(None)
        board.hears(b"\x15\x00three", -80, 7.5)
        await asyncio.sleep(0.2)
        assert len(heard) == 2

    with_modem(body)
