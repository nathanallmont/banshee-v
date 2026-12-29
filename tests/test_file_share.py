"""Item 21: offering, fetching and passing on files, on a made-up mesh and clock."""

from __future__ import annotations

import asyncio
import math
import random
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from banshee_v import carriers, file_share
from banshee_v import file_codec as codec
from banshee_v.budget import AirtimeBudget
from banshee_v.channel_keys import ChannelKeys
from banshee_v.classes import BULK
from banshee_v.data_link import DataLink, NodeKeys
from banshee_v.envelope import FILE, KINDS, EnvelopeError, Kind, Message
from banshee_v.file_codec import FileError, Later, Offer, Part, Piece, Want
from banshee_v.file_share import FileShare
from banshee_v.roles import RoleManager
from banshee_v.send_rules import DirectSends
from banshee_v.service import on_heard, on_sent_by
from banshee_v.switch import RadioSwitch, TxResult
from fake_radio import FakeRadio
from test_advert import AdvertRole
from test_roles import LORA, settle

KEY = bytes(range(16))
RNG = random.Random(21)  # noqa: S311
PHOTO = RNG.randbytes(2000)  # 14 pieces, 4 spare.


class System:
    """One banshee-v system on the made-up mesh; every packet takes a second."""

    def __init__(self, mesh: Mesh, name: str, share_s: float = math.inf) -> None:
        self.mesh, self.name, self.share_s = mesh, name, share_s
        self.channels = ChannelKeys(mesh.folder / f"{name}.json")
        self.channels.add("Family", KEY.hex())
        self.said: list[Part] = []
        self.sent_at: list[float] = []
        self.answers: list[TxResult] = []  # What the radio says next, instead of "sent".
        self.seen: list[dict[str, Any]] = []
        self.files = FileShare(
            self, on_change=self.seen.append, clock=lambda: mesh.now, wall=lambda: mesh.now
        )

    async def to_channel(self, role: str, kind: Kind, data: bytes, *, channel: str) -> Any:
        assert kind is FILE and kind.klass == BULK
        self.channels.key(channel)
        if self.answers:
            last = self.answers.pop(0)
            return SimpleNamespace(accepted=last.accepted, last=last)
        part = codec.unpack(data)
        self.said.append(part)
        self.sent_at.append(self.mesh.now)
        self.mesh.now += 1
        for other in self.mesh.systems:
            if other is not self and not self.mesh.lost(part, other):
                other.hear(part)
        return SimpleNamespace(accepted=True, last=TxResult("sent"))

    def airtime_for(self, size: int) -> float:
        return 1.0

    def bulk_wait_s(self, role: str, size: int) -> float:
        if self.share_s < 1:
            return math.inf
        used = [at for at in self.sent_at if at > self.mesh.now - 3600]
        if len(used) < self.share_s:
            return 0.0
        return used[-int(self.share_s)] + 3600 - self.mesh.now

    def hear(self, part: Part, key: bytes = KEY, where: str = "private") -> None:
        message = Message(FILE, codec.pack(part), 1)
        self.files.heard((where, key), message, None)  # type: ignore[arg-type]

    def row(self) -> dict[str, Any]:
        (row,) = self.files.snapshot()
        return row

    def count(self, kind: type) -> int:
        return sum(isinstance(part, kind) for part in self.said)


class Mesh:
    def __init__(self, folder: Path) -> None:
        self.folder, self.now = folder, 1000.0
        self.systems: list[System] = []
        self.lost: Callable[[Part, System], bool] = lambda part, to: False

    def add(self, name: str, **more: Any) -> System:
        self.systems.append(System(self, name, **more))
        return self.systems[-1]

    def run(self, for_s: float = 3600.0) -> None:
        """Until nothing is left to do, or the time is up."""
        until = self.now + for_s

        async def main() -> None:
            while self.now < until:
                waits = [await system.files.step() for system in self.systems]
                due = [wait for wait in waits if wait is not None]
                if not due:
                    return
                self.now += min(due)

        asyncio.run(main())


@pytest.fixture
def mesh(tmp_path: Path) -> Mesh:
    return Mesh(tmp_path)


def test_only_the_offer_goes_until_someone_asks(mesh: Mesh) -> None:
    a, b = mesh.add("a"), mesh.add("b")
    ref = a.files.offer("node", "Family", "cat.jpg", PHOTO)
    mesh.run()
    assert a.said == [Offer(codec.file_id(PHOTO), 2000, "cat.jpg")] and b.said == []
    row = b.row()
    assert (row["state"], row["name"], row["size"], row["mine"]) == (
        "offered",
        "cat.jpg",
        2000,
        False,
    )
    with pytest.raises(FileError, match="not been fetched"):
        b.files.saved(ref)
    b.files.get(ref, "node")
    mesh.run()
    assert b.files.saved(ref) == ("cat.jpg", PHOTO)
    assert b.count(Want) == 1 and a.count(Piece) == 18
    assert b.row()["state"] == "ready" and b.seen[-1]["state"] == "ready"


@pytest.mark.parametrize("size", [1, 151, 5000])
def test_every_size_arrives_exactly(mesh: Mesh, size: int) -> None:
    a, b = mesh.add("a"), mesh.add("b")
    data = RNG.randbytes(size)
    ref = a.files.offer("node", "Family", "x", data)
    mesh.run()
    b.files.get(ref, "node")
    mesh.run()
    assert b.files.saved(ref)[1] == data


def test_lost_pieces_within_the_spare_need_no_second_ask(mesh: Mesh) -> None:
    a, b = mesh.add("a"), mesh.add("b")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    mesh.lost = lambda part, to: isinstance(part, Piece) and part.number in (0, 3, 9, 13)
    b.files.get(ref, "node")
    mesh.run()
    assert b.files.saved(ref)[1] == PHOTO and b.count(Want) == 1


def test_a_receiver_still_short_asks_only_for_what_is_missing(mesh: Mesh) -> None:
    a, b = mesh.add("a"), mesh.add("b")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    mesh.lost = lambda part, to: isinstance(part, Piece) and part.number < 8
    b.files.get(ref, "node")
    mesh.run()
    assert b.files.saved(ref)[1] == PHOTO
    assert b.said == [
        Want(codec.file_id(PHOTO), 14, 0),
        Want(codec.file_id(PHOTO), 4, 18),
    ]
    assert a.count(Piece) == 18 + 5


def test_a_sender_that_goes_quiet_is_asked_three_more_times(mesh: Mesh) -> None:
    a, b = mesh.add("a"), mesh.add("b")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    mesh.lost = lambda part, to: True
    b.files.get(ref, "node")
    mesh.run()
    assert b.count(Want) == 4
    assert (b.row()["state"], b.row()["note"]) == ("failed", "Not enough pieces came")
    mesh.lost = lambda part, to: False
    b.files.get(ref, "node")
    mesh.run()
    assert b.row()["state"] == "ready"


def test_two_asking_at_once_share_one_sending(mesh: Mesh) -> None:
    a, b, c = mesh.add("a"), mesh.add("b"), mesh.add("c")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    b.files.get(ref, "node")
    c.files.get(ref, "node")
    mesh.run()
    assert a.count(Piece) == 18
    assert b.files.saved(ref) == c.files.saved(ref) == ("x", PHOTO)


def test_one_asking_part_way_gets_the_rest_and_a_few_more(mesh: Mesh) -> None:
    a, b, c = mesh.add("a"), mesh.add("b"), mesh.add("c")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    b.files.get(ref, "node")
    mesh.run(for_s=60)
    before = a.count(Piece)
    assert 5 < before < 15
    c.files.get(ref, "node")
    mesh.run()
    assert c.files.saved(ref)[1] == b.files.saved(ref)[1] == PHOTO
    assert a.count(Piece) < 18 + 18


def test_a_system_that_fetched_it_answers_when_the_owner_is_off(mesh: Mesh) -> None:
    a, b, c, d = (mesh.add(name) for name in "abcd")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    for system in (b, c):
        system.files.get(ref, "node")
    mesh.run()
    mesh.systems.remove(a)
    d.files.get(ref, "node")
    mesh.run()
    assert d.files.saved(ref)[1] == PHOTO
    assert sorted([b.count(Piece), c.count(Piece)]) == [0, 18]


def test_the_owner_answers_first_and_holders_stay_quiet(mesh: Mesh) -> None:
    a, b, c = mesh.add("a"), mesh.add("b"), mesh.add("c")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    b.files.get(ref, "node")
    mesh.run()
    c.files.get(ref, "node")
    mesh.run()
    assert c.row()["state"] == "ready" and b.count(Piece) == 0


def test_out_of_airtime_it_pauses_says_so_and_carries_on(mesh: Mesh) -> None:
    a, b = mesh.add("a", share_s=8), mesh.add("b")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    b.files.get(ref, "node")
    mesh.run(for_s=300)
    assert a.count(Later) == 1 and b.count(Want) == 1
    assert b.row()["note"].startswith("Paused; more in about ")
    assert any(row["paused_min"] > 30 for row in a.seen)
    mesh.run(for_s=4 * 3600)
    assert b.files.saved(ref)[1] == PHOTO
    assert b.count(Want) == 1
    assert max(sum(t <= at < t + 3600 for at in a.sent_at) for t in a.sent_at) <= 8 + 3


def test_a_lost_pause_message_is_said_again_when_asked(mesh: Mesh) -> None:
    a, b = mesh.add("a", share_s=8), mesh.add("b")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    dropped: list[Part] = []

    def first_later(part: Part, _to: System) -> bool:
        if isinstance(part, Later) and not dropped:
            dropped.append(part)
            return True
        return False

    mesh.lost = first_later
    b.files.get(ref, "node")
    mesh.run(for_s=5 * 3600)
    assert dropped and b.files.saved(ref)[1] == PHOTO


def test_a_share_too_small_for_one_piece_stops_there(mesh: Mesh) -> None:
    a, b = mesh.add("a", share_s=0), mesh.add("b")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    b.files.get(ref, "node")
    mesh.run()
    assert "share is too small" in a.row()["note"] and a.count(Piece) == 0
    assert b.row()["state"] == "failed"


def test_a_refused_piece_is_tried_again(mesh: Mesh) -> None:
    a, b = mesh.add("a"), mesh.add("b")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    a.answers = [TxResult("over_budget", wait_s=90), TxResult("queue_full")]
    mesh.run()
    assert a.count(Offer) == 1 and mesh.now >= 1120
    b.files.get(ref, "node")
    mesh.run(for_s=20)
    a.answers = [TxResult("channel_busy"), TxResult("held"), TxResult("failed")]
    mesh.run()
    assert b.files.saved(ref)[1] == PHOTO


@pytest.mark.parametrize(
    ("answers", "tries"), [([TxResult("not_attached")] * 20, 10), ([TxResult("never_fits")] * 9, 1)]
)
def test_a_node_that_cannot_send_gives_up(mesh: Mesh, answers: list[TxResult], tries: int) -> None:
    a = mesh.add("a")
    a.hear(Offer(b"12345678", 200, "x"))
    a.answers = list(answers)
    a.files.get(a.row()["id"], "node")
    mesh.run()
    assert len(answers) - len(a.answers) == tries
    assert (a.row()["state"], a.row()["note"]) == ("failed", "It could not be sent from this node")


def test_repeats_and_any_order_do_no_harm(mesh: Mesh) -> None:
    b = mesh.add("b")
    ident = codec.file_id(PHOTO)
    b.hear(Offer(ident, 2000, "x"))
    ref = b.row()["id"]
    b.files.get(ref, "node")
    for number in (17, 17, 2, 5, 5, 16, 15, 14, 0, 1, 3, 4, 6, 7, 8, 8):
        b.hear(Piece(ident, number, codec.encode(PHOTO, number)))
    assert b.row()["pieces"] == 13
    b.hear(Piece(ident, 9, codec.encode(PHOTO, 9)))
    assert b.files.saved(ref)[1] == PHOTO


def test_a_forged_piece_never_gives_a_file(mesh: Mesh) -> None:
    b = mesh.add("b")
    ident = codec.file_id(PHOTO)
    b.hear(Offer(ident, 2000, "x"))
    ref = b.row()["id"]
    b.files.get(ref, "node")
    b.hear(Piece(ident, 0, b"\0" * 143))
    b.hear(Piece(ident, 1, b"wrong size"))
    for number in range(1, 14):
        b.hear(Piece(ident, number, codec.encode(PHOTO, number)))
    assert (b.row()["state"], b.row()["pieces"]) == ("getting", 0)
    with pytest.raises(FileError):
        b.files.saved(ref)
    for number in range(14, 28):
        b.hear(Piece(ident, number, codec.encode(PHOTO, number)))
    assert b.files.saved(ref)[1] == PHOTO


def test_the_same_file_twice_is_one_entry_by_its_last_name_and_another_size_is_ignored(
    mesh: Mesh,
) -> None:
    a, b = mesh.add("a"), mesh.add("b")
    a.files.offer("node", "Family", "one.jpg", PHOTO)
    a.files.offer("node", "Family", "two.jpg", PHOTO)
    mesh.run()
    b.hear(Offer(codec.file_id(PHOTO), 30, "three.jpg"))
    assert (a.row()["name"], b.row()["name"], b.row()["size"]) == ("two.jpg", "two.jpg", 2000)


def test_a_file_offered_again_under_another_name_is_renamed_everywhere(mesh: Mesh) -> None:
    a, b = mesh.add("a"), mesh.add("b")
    a.files.offer("node", "Family", "cat.jpg", PHOTO)
    mesh.run()
    a.files.offer("node", "Family", "dog.jpg", PHOTO)
    mesh.run()
    assert (a.row()["name"], b.row()["name"], b.seen[-1]["name"]) == ("dog.jpg",) * 3


def test_a_file_no_longer_paused_stops_saying_so(mesh: Mesh) -> None:
    a, b = mesh.add("a", share_s=8), mesh.add("b")
    ref = a.files.offer("node", "Family", "cat.jpg", PHOTO)
    mesh.run()
    b.files.get(ref, "node")
    mesh.run(9000)
    notes = [row["note"] for row in b.seen]
    paused = next(at for at, note in enumerate(notes) if note.startswith("Paused"))
    assert b.row()["state"] == "ready" and not any(notes[paused + 1 :])


def test_junk_offers_push_out_only_other_offers(mesh: Mesh) -> None:
    b = mesh.add("b")
    ready = b.files.offer("node", "Family", "mine", b"data")
    b.hear(Offer(b"wanted!!", 200, "wanted"))
    wanted = next(row["id"] for row in b.files.snapshot() if row["name"] == "wanted")
    b.files.get(wanted, "node")
    for n in range(200):
        mesh.now += 1
        b.hear(Offer(n.to_bytes(8, "big"), 100, f"junk {n}"))
    rows = {row["id"]: row["name"] for row in b.files.snapshot()}
    assert len(rows) == 20 and rows[ready] == "mine" and rows[wanted] == "wanted"
    assert "junk 199" in rows.values() and "junk 0" not in rows.values()


def test_a_full_list_of_held_files_refuses_one_more(mesh: Mesh) -> None:
    a = mesh.add("a")
    refs = [a.files.offer("node", "Family", str(n), bytes([n])) for n in range(20)]
    with pytest.raises(FileError, match="remove one"):
        a.files.offer("node", "Family", "more", b"more")
    a.hear(Offer(b"12345678", 200, "x"))
    assert len(a.files.snapshot()) == 20
    a.files.remove(refs[0])
    a.files.offer("node", "Family", "more", b"more")


def test_files_go_after_a_day(mesh: Mesh) -> None:
    a, b = mesh.add("a"), mesh.add("b")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    mesh.now += 24 * 3600
    assert a.files.snapshot() == b.files.snapshot() == []
    with pytest.raises(FileError, match="expired"):
        a.files.saved(ref)


def test_cancel_and_remove(mesh: Mesh) -> None:
    a, b = mesh.add("a"), mesh.add("b")
    ref = a.files.offer("node", "Family", "x", PHOTO)
    mesh.run()
    b.files.get(ref, "node")
    mesh.run(for_s=30)
    b.files.cancel(ref)
    assert (b.row()["state"], b.row()["pieces"]) == ("offered", 0)
    a.files.remove(ref)
    before = len(a.said)
    mesh.run()
    assert len(a.said) == before and b.row()["state"] == "offered"


@pytest.mark.parametrize(
    ("channel", "data", "why"),
    [
        ("Family", b"", "empty"),
        ("Family", b"x" * 5001, "5,000 bytes"),
        ("Friends", b"x", "no such private"),
        ("", b"x", "no such private"),
    ],
)
def test_what_cannot_be_offered(mesh: Mesh, channel: str, data: bytes, why: str) -> None:
    with pytest.raises(FileError, match=why):
        mesh.add("a").files.offer("node", channel, "x", data)


def test_only_private_channels_held_and_allowed_are_heard(mesh: Mesh) -> None:
    b = mesh.add("b")
    offer = Offer(b"12345678", 200, "x")
    b.hear(offer, where="public", key=carriers.PUBLIC_KEY)
    b.hear(offer, where="node", key=b"k" * 32)
    b.hear(offer, key=b"z" * 16)
    assert b.files.snapshot() == []
    b.files._allowed = lambda: ["Other"]
    b.hear(offer)
    assert b.files.snapshot() == []


def test_a_removed_channel_ends_its_files(mesh: Mesh) -> None:
    a = mesh.add("a")
    a.files.offer("node", "Family", "x", PHOTO)
    a.channels.remove("Family")
    mesh.run()
    assert a.said == [] and a.files.snapshot() == []


def test_a_file_never_goes_on_the_public_channel() -> None:
    with pytest.raises(EnvelopeError, match="public"):
        carriers.to_channel(FILE, codec.pack(Later(b"12345678", 1)), 1, carriers.PUBLIC_KEY)


def test_budget_leaves_the_rest_of_the_share() -> None:
    now = [0.0]
    budget = AirtimeBudget(
        total_fraction=0.1, window_s=3600, shares={"node": 0.01}, clock=lambda: now[0]
    )
    assert budget.wait_for_part("node", 2.0, 0.5) == 0
    for _ in range(9):
        assert budget.request("node", 2.0, klass=BULK).allowed
    assert budget.wait_for_part("node", 2.0, 0.5) == 3600
    assert math.isinf(budget.wait_for_part("node", 19.0, 0.5))
    assert budget.request("node", 2.0, klass=BULK).allowed  # Still there for the node's chat.


def test_between_two_nodes_of_one_real_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole way: channel packets through the switch and budget, and back from the radio."""
    monkeypatch.setattr(file_share, "OWNER_DELAY_S", 0.0)
    monkeypatch.setattr(file_share, "GAP_TIMES", 0.0)

    async def main() -> None:
        link = DataLink(ChannelKeys(tmp_path / "c.json"), NodeKeys(lambda: []), kinds=KINDS)
        link.channels.add("Family", KEY.hex())
        budget = AirtimeBudget(total_fraction=0.1, window_s=3600, shares={"a": 0.05, "b": 0.05})
        radio = FakeRadio()
        switch = RadioSwitch(
            radio,
            budget,
            LORA,
            on_heard=on_heard(None, None, None, link),
            on_sent_by=on_sent_by(None, DirectSends(), lambda _: True, link.sent),
        )
        manager = RoleManager(switch, {"a": AdvertRole(), "b": AdvertRole()}, stale_after_s=600)
        link.attach(manager.send_as, 1, lambda size: size / 100, budget.wait_for_part)
        await switch.start()
        await manager.start_all()
        await settle()
        a, b = FileShare(link), FileShare(link)
        link.on_message(a.heard, "a".__eq__)
        link.on_message(b.heard, "b".__eq__)
        tasks = [asyncio.create_task(share.run()) for share in (a, b)]
        data = PHOTO[:700]
        ref = a.offer("a", "Family", "x.bin", data)
        async with asyncio.timeout(20):
            while not b.snapshot():
                await asyncio.sleep(0.01)
            b.get(ref, "b")
            while b.snapshot()[0]["state"] != "ready":
                await asyncio.sleep(0.01)
        assert b.saved(ref) == ("x.bin", data)
        assert budget.used_by_class()[BULK] == pytest.approx(budget.used_s())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await manager.stop_all()
        await switch.stop()

    asyncio.run(main())


def test_the_whole_packet_fits_and_its_length_is_known() -> None:
    for size in (10, 40, 161):
        data = codec.pack(Piece(b"12345678", 0, b"x" * (size - 10))) if size > 10 else b"\3" * 10
        (raw,) = carriers.to_channel(FILE, data, 1, KEY)
        assert len(raw) == carriers.channel_packet_bytes(size)
        assert len(raw) <= 184
