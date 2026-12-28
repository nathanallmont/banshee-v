"""Item 34 AC9: a node's advert is sent in the other area only if that site's owner picked it."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from banshee_v import site_link
from banshee_v.files import on_disk
from banshee_v.link_sends import packet_of, read
from banshee_v.send_rules import OwnPackets, repeater_rule
from banshee_v.site_link import LinkError, SiteLink
from test_app_role import until
from test_carry import A, B, Pair, carrying, handed_over, needs_openssl, quick, raw, settle, text
from test_cells import HILL, PERSON, advert, hear, key
from test_site_link import Two

__all__ = ["quick"]
ME = key(PERSON).hex()
DAY = 24 * 3600.0


@pytest.fixture(autouse=True)
def no_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(site_link, "ANNOUNCE_GAP_S", 0.0)


def on_air(link: Any, packet: bytes) -> None:
    """Our repeater added itself and sent it; the radio tells the link of each packet sent."""
    link.heard(raw(4, read(packet)[1], [B[:1], A[:1]]))


def listed(link: Any, who: str) -> dict[str, Any]:
    nodes = link.snapshot()["areas"]["there"]["nodes"]
    return next(dict(n) for n in nodes if n["name"] == who)


@needs_openssl
def test_ac9_only_a_picked_nodes_advert_is_sent_here(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        over = handed_over(pair.b)
        await settle()
        assert pair.at_a.heard == pair.at_b.heard == []  # Nobody is, until picked.
        assert listed(pair.a, "person") == {
            "name": "person",
            "kind": 1,
            "key": ME[:8],
            "id": ME,
            "picked": False,
            "announced": None,
        }
        pair.a.announce(ME, True)
        packet = raw(4, advert("person", 100), [B[:1]])
        await until(lambda: pair.at_a.heard == [packet])
        await settle()
        assert pair.at_a.heard == [packet] and pair.at_b.heard == [] and over == []
        assert pair.a.visiting(packet)  # So in the other site's part of the airtime.
        assert listed(pair.a, "person")["picked"] and not listed(pair.a, "hill")["picked"]
        assert listed(pair.a, "person")["announced"] is None  # Not on the air yet.
        on_air(pair.a, packet)
        assert "UTC" in listed(pair.a, "person")["announced"]

    carrying(tmp_path, body)


@needs_openssl
def test_ac9_sent_here_it_does_not_look_as_if_the_node_moved(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        pair.a.announce(ME, True)
        await until(lambda: len(pair.at_a.heard) == 1)
        on_air(pair.a, pair.at_a.heard[0])
        pair.a.heard(raw(4, advert("person", 100), [B[:1], A[:1], b"\x77"]))  # Passed on here.
        await settle()
        assert key(PERSON) not in pair.a._heard_here.nodes()
        assert not pair.b.could_cross(raw(2, text(1), [B[:1]]))
        assert pair.a.could_cross(raw(2, text(2), [A[:1]]))
        # Its repeater does not hand it back either, nor count it as this area's.
        pair.a.carry(A, raw(4, advert("person", 100), [B[:1], A[:1]]))
        assert pair.a.snapshot()["areas"]["kept"] == 0
        hear(two.a, "person", 200)  # Now it has.
        assert key(PERSON) in pair.a._heard_here.nodes()

    carrying(tmp_path, body)


@needs_openssl
def test_ac9_once_a_day_at_most_and_only_a_newer_advert(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        now = [1_800_000_000.0]
        pair.a._wall = lambda: now[0]
        pair.a.announce(ME, True)
        await until(lambda: len(pair.at_a.heard) == 1)
        on_air(pair.a, pair.at_a.heard[0])
        hear(two.b, "person", 200)
        await until(lambda: pair.a._heard_there.nodes()[key(PERSON)].stamp == 200)
        for later in (0.0, DAY - 60, -3600.0):  # Nor when the clock is put back.
            now[0] = 1_800_000_000.0 + later
            await settle()
            assert len(pair.at_a.heard) == 1
        pair.a.announce(ME, False)  # Nor by picking it afresh.
        pair.a.announce(ME, True)
        await settle()
        assert len(pair.at_a.heard) == 1
        now[0] = 1_800_000_000.0 + DAY + 1
        await until(lambda: len(pair.at_a.heard) == 2)
        assert pair.at_a.heard[1] == raw(4, advert("person", 200), [B[:1]])
        on_air(pair.a, pair.at_a.heard[1])
        now[0] += 3 * DAY
        await settle()
        assert len(pair.at_a.heard) == 2  # The same advert tells nobody anything new.

    carrying(tmp_path, body)


@needs_openssl
def test_ac9_one_that_did_not_get_on_the_air_is_tried_again_later(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        pair.a.announce(ME, True)
        await until(lambda: len(pair.at_a.heard) == 1)
        await settle()
        assert len(pair.at_a.heard) == 1
        pair.at_a.heard = []
        at, payload = pair.a._offered[key(PERSON)]
        pair.a._offered[key(PERSON)] = (at - site_link.ANNOUNCE_AGAIN_S - 1, payload)
        await until(lambda: len(pair.at_a.heard) == 1)

    carrying(tmp_path, body)


@needs_openssl
def test_ac9_not_for_one_heard_here_already_or_moved_here(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        hear(two.a, "person", 100)  # The same advert.
        hear(two.a, "hill", 200)  # A newer one.
        with pytest.raises(LinkError, match="not listed"):
            pair.a.announce(key(HILL).hex(), True)
        pair.a.announce(ME, True)
        await settle()
        assert pair.at_a.heard == []

    carrying(tmp_path, body)


@needs_openssl
def test_ac9_not_while_the_areas_are_not_joined_and_the_choice_is_kept(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        pair.b.share(False)
        await until(lambda: pair.a.snapshot()["carries"] == "waiting")
        pair.a._heard_there.note(advert("person", 100))
        pair.a.announce(ME, True)
        await settle()
        assert pair.at_a.heard == []
        pair.b.share(True)
        hear(two.b, "person", 200)
        await until(lambda: len(pair.at_a.heard) == 1)
        pair.a.share(False)
        pair.a.share(True)
        assert ME in SiteLink(tmp_path / "a", software="1.0")._picked()

    carrying(tmp_path, body)


@needs_openssl
def test_ac9_they_go_out_one_at_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(site_link, "ANNOUNCE_GAP_S", 60.0)

    async def body(two: Two, pair: Pair) -> None:
        pair.a.announce(ME, True)
        pair.a.announce(key(HILL).hex(), True)
        await settle()
        assert len(pair.at_a.heard) == 1

    carrying(tmp_path, body)


@needs_openssl
def test_ac9_a_picked_node_stays_in_view_so_it_can_be_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(two: Two, pair: Pair) -> None:
        monkeypatch.setattr(site_link, "MAX_SHOWN", 1)
        pair.a.announce(ME, True)
        assert pair.a.snapshot()["areas"]["there"]["nodes"][0]["name"] == "person"
        pair.a._heard_there.clear()
        there = pair.a.snapshot()["areas"]["there"]
        assert there["count"] == 0
        assert [(n["name"], n["picked"]) for n in there["nodes"]] == [("person", True)]
        pair.a.announce(ME, False)
        assert pair.a.snapshot()["areas"]["there"]["nodes"] == []

    carrying(tmp_path, body)


@needs_openssl
def test_ac9_what_may_be_picked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(two: Two, pair: Pair) -> None:
        for bad in ("", "zz", ME[:8], "00" * 32):
            with pytest.raises(LinkError, match="not listed"):
                pair.a.announce(bad, True)
            pair.a.announce(bad, False)
        monkeypatch.setattr(site_link, "MAX_PICKED", 1)
        pair.a.announce(ME, True)
        pair.a.announce(ME, True)
        with pytest.raises(LinkError, match="at most 1"):
            pair.a.announce(key(HILL).hex(), True)
        pair.a.end()
        with pytest.raises(LinkError, match="no link"):
            pair.a.announce(ME, True)

    carrying(tmp_path, body)


@needs_openssl
def test_ac9_a_file_changed_by_hand_is_read_with_care(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        pair.a.announce(ME, True)
        await until(lambda: len(pair.at_a.heard) == 1)
        on_air(pair.a, pair.at_a.heard[0])
        file = tmp_path / "a" / "site-link.json"
        await on_disk(lambda: None)  # Written by now.
        good = json.loads(file.read_text("utf-8"))
        assert good["picked"] == {ME: "person"} and good["announced"][ME][1] == 100
        for name, bad in (
            ("picked", []),
            ("picked", {"zz": "x"}),
            ("picked", {ME: 3}),
            ("announced", {ME: [1]}),
            ("announced", {ME: ["x", 1]}),
        ):
            file.write_text(json.dumps({**good, name: bad}), "utf-8")
            assert SiteLink(tmp_path / "a", software="1.0").snapshot()["state"] == "off"
        file.write_text(json.dumps(good), "utf-8")
        assert SiteLink(tmp_path / "a", software="1.0")._saved is not None

    carrying(tmp_path, body)


def test_ac9_a_banshee_v_node_may_be_announced_though_its_adverts_are_not_relayed() -> None:
    from banshee_v.build import unless_visiting

    class Link:
        def visiting(self, packet: bytes) -> bool:
            return packet == picked

    picked, other = (bytes(packet_of(4, advert(w, 1)).write_to()) for w in ("person", "hill"))
    link: Any = Link()
    rule = repeater_rule(OwnPackets(), is_banshee=unless_visiting(lambda _p: True, link))
    assert rule(picked) and not rule(other)
    assert not repeater_rule(OwnPackets(), is_banshee=unless_visiting(lambda _p: True, None))(
        picked
    )


@needs_openssl
def test_ac9_a_fault_in_it_leaves_the_link_up(tmp_path: Path) -> None:
    async def body(two: Two, pair: Pair) -> None:
        def broken(_packet: bytes) -> None:
            raise RuntimeError

        pair.at_a.hear_by_link = broken  # type: ignore[assignment,method-assign]
        pair.a.announce(ME, True)
        await settle()
        assert pair.a.snapshot()["state"] == "up"
        await asyncio.sleep(0.1)
        hear(two.a, "hill", 300)  # The rest of each tick still runs.
        await until(lambda: key(HILL) in pair.b._heard_there.nodes())

    carrying(tmp_path, body)
